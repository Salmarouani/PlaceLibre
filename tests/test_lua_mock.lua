-- Test HORS LIGNE des transitions Lua, via un petit substitut de Redis.
-- Ce test ne valide ni la concurrence réelle, ni la persistance.
-- Exécuter à la racine avec lua tests/test_lua_mock.lua (ou texlua).
unpack = unpack or table.unpack
local store, now = {}, 1000000
local function copy(x)
    if type(x) ~= "table" then return x end
    local y = {}; for k,v in pairs(x) do y[k] = copy(v) end; return y
end
-- Mock cjson : copie structurelle (aucune validation de sérialisation).
cjson = {encode=copy, decode=copy}
local function get(k)
    if not store[k] then store[k] = {} end
    return store[k]
end
local function size(t) local n=0; for _ in pairs(t or {}) do n=n+1 end; return n end
local function sorted(k, max)
    local list = {}
    for x,s in pairs(store[k] or {}) do
        if not max or s <= max then list[#list+1]=x end
    end
    table.sort(list,function(a,b)
        local za,zb=store[k][a],store[k][b]
        if za==zb then return a<b end; return za<zb
    end)
    return list
end
redis = {}
function redis.call(op,k,...)
    local a={...}
    if op=="TIME" then return {tostring(math.floor(now/1000)),tostring((now%1000)*1000)} end
    if op=="EXISTS" then return store[k] and (type(store[k])~="table" or size(store[k])>0) and 1 or 0 end
    if op=="SET" then store[k]=a[1];return "OK" end
    if op=="HSET" or op=="ZADD" then
        local field,val=a[1],a[2]
        if op=="ZADD" then field,val=a[2],tonumber(a[1]) end
        local t=get(k);local new=t[field]==nil;t[field]=copy(val);return new and 1 or 0
    end
    if op=="HGET" or op=="ZSCORE" then return (store[k] or {})[a[1]] or false end
    if op=="HEXISTS" then return (store[k] or {})[a[1]]~=nil and 1 or 0 end
    if op=="ZREM" or op=="HDEL" or op=="SREM" then
        local t=get(k);local present=t[a[1]]~=nil;t[a[1]]=nil;return present and 1 or 0
    end
    if op=="HLEN" or op=="ZCARD" then return size(store[k]) end
    if op=="SADD" then local t=get(k);local new=t[a[1]]==nil;t[a[1]]=true;return new and 1 or 0 end
    if op=="RPUSH" then local t=get(k);t[#t+1]=a[1];return #t end
    if op=="LPOP" then return table.remove(get(k),1) or false end
    if op=="LLEN" then return #(store[k] or {}) end
    if op=="LPOS" then for i,x in ipairs(store[k] or {}) do if x==a[1] then return i-1 end end;return false end
    if op=="ZRANGE" then
        local list=sorted(k);local out={};local final=a[2]==-1 and #list or math.min(#list,a[2]+1)
        for i=a[1]+1,final do out[#out+1]=list[i] end;return out
    end
    if op=="ZRANGEBYSCORE" then
        local list=sorted(k,tonumber(a[2]));local out={}
        for i=1,math.min(#list,a[5] or #list) do out[#out+1]=list[i] end;return out
    end
    if op=="ZREMRANGEBYSCORE" then
        local list=sorted(k,tonumber(a[2]));for _,x in ipairs(list) do store[k][x]=nil end;return #list
    end
    error("Commande non mockée: "..op)
end
KEYS={"ready","available","prices","queue","waiting","admitted","holds","expiry","sold","confirmed","pending"}
local script=assert(loadfile("lua/inventory.lua"))
local function run(...) ARGV={...};return script() end
assert(run("init",{{id="A1",price=10000},{id="A2",price=20000}}).ok)
assert(run("join","a").position==1)
assert(run("join","b").position==2)
assert(run("tick",1,60000).admitted==1)
assert(run("status","a").state=="ADMITTED")
assert(run("status","b").state=="WAITING")
assert(run("reserve","b","A1",1000).code=="NOT_ADMITTED")
assert(run("reserve","a","A1",1000).reservation.seat=="A1")
assert(run("reserve","a","A2",1000).reservation.seat=="A1")
assert(run("tick",1,60000).admitted==1)
assert(run("reserve","b","A1",1000).code=="SEAT_UNAVAILABLE")
assert(run("reserve","b","A2",1000).reservation.price_cents==20000)
now=now+1001
assert(run("tick",1,60000).expired==2)
assert(#run("availability").available==2)
assert(not run("confirm","a","id","event").ok)
assert(run("join","c").ok)
assert(run("tick",1,60000).admitted==1)
assert(run("reserve","c","A1",1000).ok)
assert(run("confirm","c","ticket1","event").ticket.id=="ticket1")
assert(run("confirm","c","ticket2","event").ticket.id=="ticket1")
assert(run("join","d").ok)
assert(run("tick",1,60000).admitted==1)
assert(run("reserve","d","A1",1000).code=="SEAT_UNAVAILABLE")
assert(run("reserve","d","",1000).reservation.seat=="A2")
assert(run("confirm","d","ticket3","event").ok)
local state=run("availability")
assert(state.sold==2 and state.held==0 and #state.available==0 and state.pending==2)
assert(run("join","e").ok);assert(run("tick",1,60000).admitted==1)
assert(run("reserve","e","",1000).code=="NO_SEAT")
assert(run("update_prices",{{id="A1",price=15000}}).code=="TARIFFS_LOCKED")
print("OK : transitions Lua, FIFO, expiration, idempotence, stock, update_prices et outbox (Redis mocké).")
