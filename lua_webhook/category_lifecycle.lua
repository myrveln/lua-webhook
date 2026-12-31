local random = require "resty.random"
local str = require "resty.string"

local M = {}

local create_script = [[
local now = tonumber(redis.call("TIME")[1])
if redis.call("EXISTS", KEYS[1]) ~= 0 then return {"COLLISION"} end
local hard = now + tonumber(ARGV[1])
local expiry = math.min(hard, now + tonumber(ARGV[2]))
redis.call("HSET", KEYS[1], "hard", hard, "expiry", expiry)
redis.call("EXPIREAT", KEYS[1], expiry)
return {"OK", tostring(hard), tostring(expiry)}
]]

local check_script = [[
local now = tonumber(redis.call("TIME")[1])
local hard = tonumber(redis.call("HGET", KEYS[1], "hard"))
local expiry = tonumber(redis.call("HGET", KEYS[1], "expiry"))
if not hard or not expiry or hard <= now or expiry <= now then return {"EXPIRED"} end
return {"OK"}
]]

local store_script = [[
local now = tonumber(redis.call("TIME")[1])
local hard = tonumber(redis.call("HGET", KEYS[1], "hard"))
local expiry = tonumber(redis.call("HGET", KEYS[1], "expiry"))
if not hard or not expiry or expiry <= now or hard <= now then return {"EXPIRED"} end
local field = "entry:" .. ARGV[1]
if redis.call("HEXISTS", KEYS[1], field) == 0 then
    local limit = tonumber(ARGV[4])
    if redis.call("HLEN", KEYS[1]) - 2 >= limit then
        local fields = redis.call("HKEYS", KEYS[1])
        for _, name in ipairs(fields) do
            local key = name:match("^entry:(.*)$")
            if key and redis.call("EXISTS", ARGV[5] .. key) == 0 then
                redis.call("HDEL", KEYS[1], name)
            end
        end
    end
    if redis.call("HLEN", KEYS[1]) - 2 >= limit then return {"FULL"} end
end
local deadline = math.min(hard, now + tonumber(ARGV[3]))
local actual = math.min(deadline, expiry)
if actual <= now then return {"EXPIRED"} end
redis.call("SET", KEYS[2], ARGV[2], "EX", actual - now)
redis.call("HSET", KEYS[1], field, deadline)
return {"OK", tostring(actual - now)}
]]

local index_script = [[
local now = tonumber(redis.call("TIME")[1])
local expiry = tonumber(redis.call("HGET", KEYS[1], "expiry"))
if not expiry or expiry <= now then return {"EXPIRED"} end
if redis.call("EXISTS", KEYS[2]) == 0 then return {"NOT_FOUND"} end
local global_type = redis.call("TYPE", KEYS[3]).ok
local category_type = redis.call("TYPE", KEYS[4]).ok
local counts_type = redis.call("TYPE", KEYS[5]).ok
if (global_type ~= "none" and global_type ~= "zset")
    or (category_type ~= "none" and category_type ~= "zset")
    or (counts_type ~= "none" and counts_type ~= "hash") then return {"BAD_INDEX"} end
redis.call("ZADD", KEYS[3], ARGV[1], ARGV[2])
local added = redis.call("ZADD", KEYS[4], ARGV[1], ARGV[2])
if added == 1 then redis.call("HINCRBY", KEYS[5], ARGV[3], 1) end
redis.call("EXPIREAT", KEYS[4], expiry)
return {"OK"}
]]

local touch_script = [[
local now = tonumber(redis.call("TIME")[1])
local hard = tonumber(redis.call("HGET", KEYS[1], "hard"))
local old_expiry = tonumber(redis.call("HGET", KEYS[1], "expiry"))
if not hard or not old_expiry or old_expiry <= now or hard <= now then return {"EXPIRED"} end
local expiry = math.min(hard, now + tonumber(ARGV[1]))
local fields = redis.call("HGETALL", KEYS[1])
for i = 1, #fields, 2 do
    local key = fields[i]:match("^entry:(.*)$")
    if key then
        local deadline = tonumber(fields[i + 1])
        if not deadline then return {"CORRUPT"} end
        local data_key = ARGV[2] .. key
        if redis.call("EXISTS", data_key) == 1 then
            local actual = math.min(expiry, deadline)
            redis.call("EXPIREAT", data_key, actual)
            redis.call("EXPIREAT", ARGV[3] .. key, actual)
            if ARGV[4] ~= ARGV[3] then redis.call("EXPIREAT", ARGV[4] .. key, actual) end
        else
            redis.call("HDEL", KEYS[1], fields[i])
        end
    end
end
redis.call("HSET", KEYS[1], "expiry", expiry)
redis.call("EXPIREAT", KEYS[1], expiry)
redis.call("EXPIREAT", KEYS[2], expiry)
return {"OK", tostring(hard), tostring(expiry)}
]]

local extend_script = [[
local now = tonumber(redis.call("TIME")[1])
local hard = tonumber(redis.call("HGET", KEYS[1], "hard"))
local expiry = tonumber(redis.call("HGET", KEYS[1], "expiry"))
if not hard or not expiry or expiry <= now or hard <= now then return {"EXPIRED"} end
if redis.call("EXISTS", KEYS[2]) == 0 then return {"NOT_FOUND"} end
local deadline = math.min(hard, now + tonumber(ARGV[2]))
local actual = math.min(expiry, deadline)
if actual <= now then return {"EXPIRED"} end
redis.call("HSET", KEYS[1], "entry:" .. ARGV[1], deadline)
redis.call("EXPIREAT", KEYS[2], actual)
redis.call("EXPIREAT", KEYS[3], actual)
if KEYS[4] ~= KEYS[3] then redis.call("EXPIREAT", KEYS[4], actual) end
return {"OK", tostring(actual - now)}
]]

local callback_script = [[
local now = tonumber(redis.call("TIME")[1])
local expiry = tonumber(redis.call("HGET", KEYS[1], "expiry"))
local deadline = tonumber(redis.call("HGET", KEYS[1], "entry:" .. ARGV[1]))
if not expiry or not deadline or expiry <= now then return {"EXPIRED"} end
if redis.call("EXISTS", KEYS[2]) == 0 then return {"NOT_FOUND"} end
local actual = math.min(expiry, deadline)
if actual <= now then return {"EXPIRED"} end
redis.call("SET", KEYS[3], ARGV[2], "EX", actual - now)
return {"OK"}
]]

function M.key(cfg, category)
    return cfg.CATEGORY_LIFECYCLE_PREFIX .. category
end

function M.managed(cfg, category)
    return cfg.MANAGED_CATEGORIES and category ~= cfg.DEFAULT_CATEGORY
end

function M.check(red, cfg, category)
    if not M.managed(cfg, category) then return true end
    if type(category) ~= "string" or #category ~= 64 or not category:match("^[0-9a-f]+$") then
        return false, "EXPIRED"
    end
    local result, err = red:eval(check_script, 1, M.key(cfg, category))
    if not result then return nil, err end
    if result[1] == "EXPIRED" then return false, "EXPIRED" end
    if result[1] ~= "OK" then return nil, result[1] end
    return true
end

function M.create(red, cfg)
    local bytes, err = random.bytes(32, true)
    if not bytes then return nil, err end
    local category = str.to_hex(bytes)
    if category == cfg.DEFAULT_CATEGORY then return nil, "COLLISION" end
    local result, redis_err = red:eval(create_script, 1, M.key(cfg, category),
        cfg.CATEGORY_MAX_AGE, cfg.CATEGORY_IDLE_TTL)
    if not result then return nil, redis_err end
    if result[1] ~= "OK" then return nil, result[1] end
    return { category = category, hard_expires_at = tonumber(result[2]), expires_at = tonumber(result[3]) }
end

function M.store(red, cfg, category, key, value, ttl)
    if not M.managed(cfg, category) then
        local ok, err = red:set(cfg.PREFIX .. key, value, "EX", ttl)
        if not ok then return nil, err end
        return ttl
    end
    local result, err = red:eval(store_script, 2, M.key(cfg, category), cfg.PREFIX .. key,
        key, value, ttl, cfg.CATEGORY_ENTRY_LIMIT, cfg.PREFIX)
    if not result then return nil, err end
    if result[1] ~= "OK" then return nil, result[1] end
    return tonumber(result[2])
end

function M.touch(red, cfg, category)
    local result, err = red:eval(touch_script, 2, M.key(cfg, category), cfg.INDEX_CAT_PREFIX .. category,
        cfg.CATEGORY_IDLE_TTL, cfg.PREFIX, cfg.CALLBACK_PREFIX, cfg.PREFIX .. "callback:")
    if not result then return nil, err end
    if result[1] ~= "OK" then return nil, result[1] end
    return { hard_expires_at = tonumber(result[2]), expires_at = tonumber(result[3]) }
end

function M.index(red, cfg, category, key, score)
    local result, err = red:eval(index_script, 5, M.key(cfg, category), cfg.PREFIX .. key,
        cfg.INDEX_KEY, cfg.INDEX_CAT_PREFIX .. category, cfg.CATEGORY_COUNT_KEY, score, key, category)
    if not result then return nil, err end
    if result[1] ~= "OK" then return nil, result[1] end
    return true
end

function M.extend(red, cfg, category, key, ttl)
    local result, err = red:eval(extend_script, 4, M.key(cfg, category), cfg.PREFIX .. key,
        cfg.CALLBACK_PREFIX .. key, cfg.PREFIX .. "callback:" .. key, key, ttl)
    if not result then return nil, err end
    if result[1] ~= "OK" then return nil, result[1] end
    return tonumber(result[2])
end

function M.callback(red, cfg, category, key, value)
    local result, err = red:eval(callback_script, 3, M.key(cfg, category), cfg.PREFIX .. key,
        cfg.CALLBACK_PREFIX .. key, key, value)
    if not result then return nil, err end
    if result[1] ~= "OK" then return nil, result[1] end
    return true
end

return M
