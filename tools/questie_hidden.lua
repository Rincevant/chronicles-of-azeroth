-- Lists what Questie hides on the WoW Forever client, by running its own correction files the
-- way it runs them on Forever: the quests it hides, and the world events whose quests it shows
-- only while the event is on, with their dates.
--
-- Usage: lua5.1 questie_hidden.lua <Questie checkout> <output.txt>
--
-- One record per line, fields separated by tabs:
--   hidden <questID>
--   event <name> <start D/M> <start H:M> <end D/M> <end H:M>      (dates of every year)
--   lunar <year, two digits> <start D/M> <start H:M> <end D/M> <end H:M>
--   quest <questID> <event name> [<start D/M> <end D/M> [<start H:M> <end H:M>]]
-- An event Questie leaves out of Forever has no "event" line, and the quests it hides even
-- during their event have no "quest" line.

local root, outPath = arg[1], arg[2]
assert(root and outPath, "usage: questie_hidden.lua <Questie checkout> <output.txt>")
local corrections = root .. "/Database/Corrections/"

-------------------------------------------------------------------------------
-- The environment of Questie on Forever
-------------------------------------------------------------------------------

WOW_PROJECT_ID = 18 -- WOW_PROJECT_CAMELOT: Forever, which Questie runs with the content of Era

local modules = {}
local function module(_, name)
    modules[name] = modules[name] or { private = {} }
    return modules[name]
end
QuestieLoader = { CreateModule = module, ImportModule = module }
Questie = { IsForever = true, Debug = function() end, DEBUG_DEVELOP = 0 }

local expansions = module(nil, "Expansions")
expansions.Era, expansions.Tbc, expansions.Wotlk, expansions.Cata, expansions.MoP = 1, 2, 3, 4, 5
expansions.Current = expansions.Era

local function run(path)
    assert(loadfile(corrections .. path))()
end

run("ContentPhases/ContentPhases.lua")
run("ContentPhases/Forever.lua")
run("QuestieQuestBlacklist.lua")
run("Holidays/QuestieEvent.lua")
local event = modules.QuestieEvent
for _, holiday in ipairs({ "Brewfest", "ChildrensWeek", "DarkmoonFaire", "DayOfTheDead", "HallowsEnd",
        "HarvestFestival", "LoveIsInTheAir", "LunarFestival", "Midsummer", "Noblegarden",
        "PilgrimsBounty", "WinterVeil" }) do
    run("Holidays/quests/" .. holiday .. ".lua")
end

-------------------------------------------------------------------------------
-- Output
-------------------------------------------------------------------------------

local lines = {}
local function emit(...)
    lines[#lines + 1] = table.concat({ ... }, "\t")
end
local function clock(hour, minute)
    return string.format("%d:%02d", hour or 0, minute or 0)
end
local function dates(range)
    return range.startDate, clock(range.startHour, range.startMinute), range.endDate,
        clock(range.endHour or 23, range.endHour and range.endMinute or 59)
end

-- A string value (HIDE_ON_MAP) only keeps a quest off the map: the quest still exists.
for questID, hidden in pairs(modules.QuestieQuestBlacklist:Load()) do
    if hidden == true then
        emit("hidden", questID)
    end
end

-- The dates Questie uses on Era, which are the ones of Forever; false leaves an event out.
local eventDates = {}
for name, range in pairs(event.eventDates) do
    eventDates[name] = range
end
for name, range in pairs(event.eventDateCorrections.CLASSIC) do
    eventDates[name] = range or nil
end
for name, range in pairs(eventDates) do
    -- The Darkmoon Faire has no fixed dates: it comes back every month.
    emit("event", name, dates(range))
end
emit("event", "Darkmoon Faire")
for year, range in pairs(event.lunarFestival.DEFAULT) do
    emit("lunar", year, dates(range))
end

for _, quest in ipairs(event.eventQuests) do
    local name, questID, startDate, endDate, startTime, endTime, hide = unpack(quest, 1, 7)
    if not hide then
        emit("quest", questID, name, startDate or "", endDate or "", startTime or "", endTime or "")
    end
end

table.sort(lines)
local file = assert(io.open(outPath, "wb"))
file:write(table.concat(lines, "\n"), "\n")
file:close()
