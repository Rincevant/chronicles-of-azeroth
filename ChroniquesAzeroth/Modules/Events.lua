-- World events.
--
-- The quests of a world event are offered only while the event is on, so they are shown only
-- then, as Questie does on Forever. The dates come from Questie through the generated data:
-- the same days every year, the Lunar Festival's days of each year, and the Darkmoon Faire,
-- which comes back every month on days worked out here. The time is the realm's when the
-- client gives it. The events are checked again every minute while the game runs, and a
-- change of the events on refreshes the quest progress.

local _, ns = ...

local Events = ns:RegisterModule("Events")

local CHECK_INTERVAL = 60

-- The Darkmoon Faire starts on the Monday after the first full weekend of the month, at 4:00,
-- and lasts a week; indexed by the weekday of the 1st (1 = Sunday).
local FAIRE_START_DAY = { 9, 8, 7, 6, 5, 4, 10 }
local FAIRE_HOUR, FAIRE_DAYS = 4, 7

local active = {}

-- A moment as a number that sorts within a year: month, day, hour and minute.
local function stamp(month, day, hour, minute)
    return ((month * 100 + day) * 100 + hour) * 100 + minute
end

-- Whether `now` lies between two moments of the year, the range possibly running over the
-- new year.
local function within(now, startDay, startMonth, startHour, startMinute, endDay, endMonth, endHour, endMinute)
    local first = stamp(startMonth, startDay, startHour, startMinute)
    local last = stamp(endMonth, endDay, endHour, endMinute)
    if first <= last then
        return now >= first and now <= last
    end
    return now >= first or now <= last
end

local function withinDates(now, dates, offset)
    offset = offset or 0
    return within(now, dates[offset + 1], dates[offset + 2], dates[offset + 3], dates[offset + 4],
        dates[offset + 5], dates[offset + 6], dates[offset + 7], dates[offset + 8])
end

local function faireIsOn(time)
    local first = date("*t", _G.time({ year = time.year, month = time.month, day = 1, hour = 12 }))
    local startDay = FAIRE_START_DAY[first.wday]
    local now = stamp(time.month, time.day, time.hour, time.minute)
    return now >= stamp(time.month, startDay, FAIRE_HOUR, 0)
        and now < stamp(time.month, startDay + FAIRE_DAYS, FAIRE_HOUR, 0)
end

-- The events on at a given time ({ year, month, day, hour, minute }).
function Events.ActiveAt(time)
    local data = ns.Data.Events
    local now = stamp(time.month, time.day, time.hour, time.minute)
    local result = {}
    for name, dates in pairs(data.dates) do
        if withinDates(now, dates) then result[name] = true end
    end
    local lunar = data.lunar[time.year % 100]
    if lunar and withinDates(now, lunar) then result["Lunar Festival"] = true end
    for name in pairs(data.monthly) do
        if faireIsOn(time) then result[name] = true end
    end
    return result, now
end

local function describe(set)
    local names = {}
    for name in pairs(set) do names[#names + 1] = name end
    table.sort(names)
    return #names > 0 and table.concat(names, ", ") or "none"
end

local function sameSet(a, b)
    for name in pairs(a) do if not b[name] then return false end end
    for name in pairs(b) do if not a[name] then return false end end
    return true
end

local now = 0

-- Reads the time and the events on; tells the rest of the addon when they changed.
function Events:Check(login)
    local time, source = ns.Compat.GetCalendarTime()
    local current
    current, now = Events.ActiveAt(time)
    if login or not sameSet(current, active) then
        active = current
        ns.Log:Info("World events on (%s time %d-%02d-%02d %02d:%02d): %s", source, time.year, time.month,
            time.day, time.hour, time.minute, describe(active))
        if not login then ns:SendMessage("CA_EVENTS_CHANGED") end
    end
end

function Events:OnLogin()
    self:Check(true)
    C_Timer.NewTicker(CHECK_INTERVAL, function() ns:SafeCall("Events.Check", Events.Check, Events) end)
end

function Events:IsActive(name)
    return active[name] == true
end

-- The event a quest belongs to, when it is shown only during that event.
function Events.EventOf(questID)
    local entry = ns.Data.Events.quests[questID]
    return type(entry) == "table" and entry[1] or entry
end

-- Whether a quest is offered now: always for a quest outside the events, otherwise while its
-- event is on, and within its own days when it has some.
function Events:IsOffered(questID)
    local entry = ns.Data.Events.quests[questID]
    if entry == nil then return true end
    if type(entry) ~= "table" then return active[entry] == true end
    return active[entry[1]] == true and withinDates(now, entry, 1)
end
