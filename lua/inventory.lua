-- Toutes les clés d'un événement sont passées explicitement (KEYS).
local ready, available, prices, queue, waiting, admitted, holds, expiry,
      sold, confirmed, pending = unpack(KEYS)
local op = ARGV[1]
local function result(t)
    return cjson.encode(t)
end
local function error(code)
    return result({ok=false, code=code})
end

-- Initialisation atomique à partir des places et tarifs issus de MongoDB.
if op == "init" then
    if redis.call("EXISTS", ready) == 1 then
        return result({ok=true, existing=true})
    end
    -- Ne jamais écraser un inventaire partiellement présent.
    for i=2,#KEYS do
        if redis.call("EXISTS", KEYS[i]) == 1 then
            return error("PARTIAL_INVENTORY")
        end
    end
    local seats = cjson.decode(ARGV[2])
    for _, seat in ipairs(seats) do
        redis.call("ZADD", available, 0, seat.id)
        redis.call("HSET", prices, seat.id, seat.price)
    end
    redis.call("SET", ready, "1")
    return result({ok=true, capacity=#seats})
end
if redis.call("EXISTS", ready) == 0 then
    return error("NOT_READY")
end

-- Horloge du serveur Redis : tous les clients utilisent la même référence.
local t = redis.call("TIME")
local now = tonumber(t[1])*1000 + math.floor(tonumber(t[2])/1000)

-- Rend une place disponible si sa réservation est réellement expirée.
local function release(token)
    local raw = redis.call("HGET", holds, token)
    if not raw then return false end
    local h = cjson.decode(raw)
    if h.expires_at > now then return false end
    redis.call("HDEL", holds, token)
    redis.call("ZREM", expiry, token)
    -- Garde supplémentaire : une place vendue ne doit jamais revenir.
    if redis.call("HEXISTS", sold, h.seat) == 0 then
        redis.call("ZADD", available, 0, h.seat)
    end
    return true
end

-- Travail borné pour ne pas bloquer Redis longtemps.
local function reap()
    local expired = redis.call("ZRANGEBYSCORE", expiry, "-inf", now,
                               "LIMIT", 0, 200)
    for _, token in ipairs(expired) do release(token) end
    redis.call("ZREMRANGEBYSCORE", admitted, "-inf", now)
    return #expired
end

if op == "join" then
    local token = ARGV[2]
    -- RPUSH + LPOP assurent FIFO pour l'admission.
    if redis.call("SADD", waiting, token) == 1 then
        redis.call("RPUSH", queue, token)
    end
    return result({ok=true, token=token, position=redis.call("LLEN", queue)})
end

if op == "tick" then
    local expired = reap()
    local capacity = math.max(0, tonumber(ARGV[2])-redis.call("ZCARD", admitted))
    local count = math.min(capacity, 100)
    local n = 0
    for i=1,count do
        local token = redis.call("LPOP", queue)
        if not token then break end
        redis.call("SREM", waiting, token)
        redis.call("ZADD", admitted, now+tonumber(ARGV[3]), token)
        n = n+1
    end
    return result({ok=true, expired=expired, admitted=n})
end

if op == "status" then
    local token = ARGV[2]
    local total_waiting = redis.call("LLEN", queue)
    local total_admitted = redis.call("ZCARD", admitted)
    local until_at = redis.call("ZSCORE", admitted, token)
    if until_at and tonumber(until_at) > now then
        return result({ok=true, state="ADMITTED", expires_at=tonumber(until_at),
                       remaining_ms=math.max(0, tonumber(until_at)-now),
                       server_time=now, waiting=total_waiting, admitted=total_admitted})
    end
    local position = redis.call("LPOS", queue, token)
    if position then
        return result({ok=true, state="WAITING", position=position+1,
                       waiting=total_waiting, admitted=total_admitted, server_time=now})
    end
    return result({ok=true, state="FINISHED_OR_EXPIRED",
                   waiting=total_waiting, admitted=total_admitted, server_time=now})
end

if op == "reserve" then
    local token, seat = ARGV[2], ARGV[3]
    -- Une nouvelle tentative avec le même token ne bloque pas une 2e place.
    local existing = redis.call("HGET", holds, token)
    if existing then
        if release(token) then return error("EXPIRED") end
        local ex = cjson.decode(existing)
        return result({ok=true, reservation=ex, server_time=now,
                       remaining_ms=math.max(0, ex.expires_at-now)})
    end
    if redis.call("HEXISTS", confirmed, token) == 1 then
        return error("ALREADY_CONFIRMED")
    end
    local admission = redis.call("ZSCORE", admitted, token)
    if not admission or tonumber(admission) <= now then
        return error("NOT_ADMITTED")
    end
    reap()
    -- Choix manuel ou automatique.
    if seat == "" then
        local first = redis.call("ZRANGE", available, 0, 0)
        seat = first[1]
        if not seat then
            redis.call("ZREM", admitted, token)
            return error("NO_SEAT")
        end
    end
    local price = redis.call("HGET", prices, seat)
    if not price then return error("INVALID_SEAT") end
    if redis.call("HEXISTS", sold, seat) == 1 or
       redis.call("ZREM", available, seat) ~= 1 then
        return error("SEAT_UNAVAILABLE")
    end
    local h = {id=token, seat=seat, price_cents=tonumber(price),
               expires_at=now+tonumber(ARGV[4])}
    redis.call("ZREM", admitted, token)
    redis.call("HSET", holds, token, cjson.encode(h))
    redis.call("ZADD", expiry, h.expires_at, token)
    return result({ok=true, reservation=h, server_time=now,
                   remaining_ms=math.max(0, h.expires_at-now)})
end

if op == "confirm" then
    local token, ticket_id, event_id = ARGV[2], ARGV[3], ARGV[4]
    -- Idempotence : un retry rend toujours le même billet.
    local done = redis.call("HGET", confirmed, token)
    if done then
        return result({ok=true, ticket=cjson.decode(done)})
    end
    local raw = redis.call("HGET", holds, token)
    if not raw then return error("NO_RESERVATION") end
    if release(token) then return error("EXPIRED") end
    local h = cjson.decode(raw)
    if redis.call("HEXISTS", sold, h.seat) == 1 then
        return error("ALREADY_SOLD")
    end
    local ticket = {id=ticket_id, event_id=event_id, seat_id=h.seat,
                    price_cents=h.price_cents, issued_at_ms=now}
    local encoded = cjson.encode(ticket)
    redis.call("HSET", sold, h.seat, ticket_id)
    redis.call("HDEL", holds, token)
    redis.call("ZREM", expiry, token)
    redis.call("HSET", confirmed, token, encoded)
    -- Outbox : la vente et le message à persister sont une seule opération.
    redis.call("HSET", pending, ticket_id, encoded)
    return result({ok=true, ticket=ticket})
end

if op == "availability" then
    reap()
    return result({ok=true, available=redis.call("ZRANGE", available, 0, -1),
                   held=redis.call("HLEN", holds), sold=redis.call("HLEN", sold),
                   waiting=redis.call("LLEN", queue),
                   admitted=redis.call("ZCARD", admitted),
                   pending=redis.call("HLEN", pending),
                   server_time=now})
end

-- Mise à jour atomique des tarifs uniquement si aucune réservation/vente n'existe.
if op == "update_prices" then
    reap()
    if redis.call("HLEN", holds) > 0 or redis.call("HLEN", sold) > 0 or
       redis.call("HLEN", pending) > 0 then
        return error("TARIFFS_LOCKED")
    end
    local seats = cjson.decode(ARGV[2])
    for _, seat in ipairs(seats) do
        if redis.call("HEXISTS", prices, seat.id) == 0 then
            return error("INVALID_SEAT")
        end
    end
    for _, seat in ipairs(seats) do
        redis.call("HSET", prices, seat.id, seat.price)
    end
    return result({ok=true, updated=#seats})
end
return error("UNKNOWN_OPERATION")
