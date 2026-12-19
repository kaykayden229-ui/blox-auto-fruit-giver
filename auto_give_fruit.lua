--[[
    ================================================================
    Blox Fruits: автовыдача фрукта покупателю через торговый стол
    ================================================================
    Один файл, вставить в executor целиком.

    Архитектура:
      1. CONFIG: все настройки (тайминги, скорость, имена remote'ов,
         поиск столов, пути к GUI трейда, цвета).
      2. Утилиты: лог, безопасный pcall, ожидание с таймаутом и
         проверкой флага остановки (sleep / waitUntil).
      3. Remotes: обёртки invokeComm / TradeAPI. Все названия в CONFIG.
      4. Inventory / Players: чтение фруктов и поиск покупателя.
      5. Tables: getTradeTables() (авто-поиск + запасные координаты),
         выбор следующего свободного стола по кругу.
      6. Movement: полёт отрезками через TweenService, noclip,
         ожидание стриминга, посадка на сиденье.
      7. Trade: чтение окна трейда (собеседник, мои/его предметы),
         добавление фрукта, проверки безопасности, подтверждение.
      8. StateMachine: IDLE → GOTO_TABLE → WAIT_BUYER → TRADING → DONE/ERROR.
      9. GUI: тёмное перетаскиваемое окно со сворачиванием.

    ВАЖНО: всё, что помечено "ПРОВЕРЬ", зависит от текущей версии игры.
    Сверь через Remote Spy / Dex (см. список в конце файла).
]]

----------------------------------------------------------------
-- 0. ЗАЩИТА ОТ ПОВТОРНОГО ЗАПУСКА
----------------------------------------------------------------
local GLOBAL_KEY = "__AutoFruitGiver_v1"
local genv = (type(getgenv) == "function" and getgenv()) or _G

-- Полный автоматизм: в автозапуске Saiko лежит
--   getgenv().AUTOGIVE = { url = "http://127.0.0.1:8000", farm = "ключ фермы из панели" }
-- Тогда скрипт работает только в Blox Fruits, сам выбирает команду и сам включает автовыдачу.
local AUTO = type(genv.AUTOGIVE) == "table" and genv.AUTOGIVE or nil
if AUTO and (AUTO.farm or AUTO.key) and AUTO.anyPlace ~= true then
    local BLOX_FRUITS = { [2753915549] = true, [4442272183] = true, [7449423635] = true }
    if not BLOX_FRUITS[game.PlaceId] then return end
end

if genv[GLOBAL_KEY] and type(genv[GLOBAL_KEY].destroy) == "function" then
    -- Старый экземпляр: останавливаем и удаляем его GUI
    pcall(genv[GLOBAL_KEY].destroy)
end

----------------------------------------------------------------
-- 1. КОНФИГ
----------------------------------------------------------------
local CONFIG = {
    -- Тайминги
    WaitPerTable      = 300,   -- сек ожидания покупателя на одном столе (по умолчанию, меняется в GUI)
    MinWaitPerTable   = 300,   -- минимум, меньше GUI не позволит (5 минут)
    TradeOpenTimeout  = 15,    -- сек ожидания открытия окна трейда после того, как покупатель сел
    TradeTimeout      = 90,    -- сек на весь трейд (от открытия до завершения)
    StreamTimeout     = 10,    -- сек ожидания прогрузки области (StreamingEnabled)
    SitTimeout        = 5,     -- сек на попытку сесть на сиденье
    PollInterval      = 0.25,  -- шаг опроса в циклах ожидания

    -- Перемещение
    FlySpeed          = 120,   -- скорость полёта (studs/сек). Слишком большая = риск кика античитом
    SegmentLength     = 150,   -- длина одного отрезка полёта (studs)
    SegmentPause      = 0.05,  -- пауза между отрезками
    FlyHeightOffset   = 4,     -- на сколько выше стола подлетать перед посадкой
    TeleportDetectDist = 60,   -- если персонажа "унесло" дальше этого от ожидаемой точки — считаем, что его телепортировало

    -- Повторы
    MaxRetries        = 3,     -- сколько раз пробовать заново после смерти/телепорта/ошибки

    -- Безопасность трейда
    RequirePayment     = false, -- "Требовать оплату в окне трейда" (меняется в GUI)
    -- В игре есть правило: разница ценности сторон не больше 40% (BottomTitle "Max. 40%").
    -- Отдать фрукт "за ничего" игра может не дать, поэтому предметы покупателя по умолчанию РАЗРЕШЕНЫ.
    AllowBuyerItems    = true,
    WaitValueBalance   = true,  -- ждать, пока разница ценности станет допустимой (<= Max, обычно 40%), и только потом жать Accept
    ValueMaxDefault    = 40,    -- если в BottomTitle не удалось прочитать "Max. N%"
    ValueWaitTimeout   = 180,   -- сек ожидания, пока покупатель доложит предметы до нужной ценности  -- false: отменять, если покупатель что-то положил (и оплата не требуется)
    StrictPartnerCheck = true,  -- true: НЕ подтверждать, если не удалось прочитать ник собеседника из окна трейда
    StrictItemCheck    = true,  -- true: НЕ подтверждать, если не удалось убедиться, что в моём окне именно нужный фрукт

    ------------------------------------------------------------
    -- Remote'ы (ПРОВЕРЬ через Remote Spy)
    ------------------------------------------------------------
    -- ReplicatedStorage.Remotes.CommF_ (RemoteFunction) — основной "командный" remote Blox Fruits.
    --   CommF_:InvokeServer("getInventory")  -> массив таблиц предметов:
    --       { Name = "Flame-Flame", Type = "Blox Fruit", Rarity = 1, Value = ..., Count = ... }
    RemotesFolder     = "Remotes",
    CommRemote        = "CommF_",
    InventoryCommand  = "getInventory",
    -- Запасные команды инвентаря (пробуются по порядку, если основная не дала фруктов)
    InventoryCommandsFallback = { "getInventoryFruits", "GetFruits" },

    -- Трейд в текущей версии делается через окно PlayerGui.Main.Trade (как руками).
    -- В Remotes есть TradeFunction / TradeEvent, но их аргументы не подтверждены Remote Spy,
    -- поэтому по умолчанию remote НЕ используется (UseTradeRemote = false).
    UseTradeRemote    = false,
    TradeRemote       = "TradeFunction",
    TradeCommands = {
        AddFruit = "addItem",
        Accept   = "accept",
        Cancel   = "cancel",
    },

    ------------------------------------------------------------
    -- Окно трейда (сверено по диагностике, декабрь 2026)
    --   PlayerGui.Main.Trade
    --     Container.1 / Container.2      — стороны; у каждой TextLabel с ником и Frame с предметами
    --       Frame.<id> (ImageButton)     — предмет; Title.TextLabel = имя фрукта ("Tiger")
    --       Frame.AddButton              — "+" открывает список своих фруктов
    --     Container.FrameAdd.Frame.<id>  — список своих фруктов для добавления
    --     Info.Accept / Info.Cancel      — кнопки; Info.Ready1/Ready2 — статусы готовности
    --     BottomTitle                    — "Value difference: X% (Max. 40%)"
    ------------------------------------------------------------
    TradeGui = {
        WindowPath   = { "Main", "Trade" },
        Container    = "Container",
        ItemsFrame   = "Frame",
        AddButton    = "AddButton",
        Picker       = "FrameAdd",
        SkipItems    = { Template = true, EmptyTemplate = true, AddButton = true, Back = true },
        Info         = "Info",
        Accept       = "Accept",
        Cancel       = "Cancel",
        ReadyLabels  = { "Ready1", "Ready2" },
        NotReadyText = "not ready",
        BottomTitle  = "BottomTitle",
    },

    ------------------------------------------------------------
    -- Инвентарь
    ------------------------------------------------------------
    FruitTypes = { ["Blox Fruit"] = true, ["Fruit"] = true }, -- значения поля Type у фруктов
    -- Если Type не из списка выше, но содержит слово "fruit" (регистр не важен), тоже считаем фруктом
    FruitTypeContains = "fruit",
    -- Показывать фрукты из Backpack (физические, не в хранилище). Обычно их НЕЛЬЗЯ положить в трейд, поэтому выкл.
    IncludeBackpackFruits = false,

    ------------------------------------------------------------
    -- Торговые столы (ПРОВЕРЬ через Dex)
    ------------------------------------------------------------
    Tables = {
        -- Явные пути к папкам со столами (ищутся от Workspace). Если найдена — используется в первую очередь.
        FolderPaths = {
            { "Map", "TradeTables" },
            { "TradeTables" },
            { "Map", "Cafe", "TradeTables" },
        },
        -- Ключевые слова в именах моделей-предков сиденья (регистр не важен)
        NameKeywords = { "trade", "trading" },
        -- Ключевые слова в ProximityPrompt (ActionText/ObjectText)
        PromptKeywords = { "trade", "trading" },
        -- Максимальное расстояние между сиденьями одного стола
        SeatsMaxGap = 16,
        -- Радиус поиска сидений вокруг запасной координаты
        FallbackSearchRadius = 25,
        -- Если все столы заняты: ждать, пока какой-нибудь освободится (секунд), потом сдаться
        WaitFreeTimeout = 900,
    },
    -- Запасные координаты столов (если авто-поиск ничего не нашёл). ЗАПОЛНИ под свой сервер/море.
    -- Чтобы узнать координату: встань у стола и выполни в консоли
    --   print(game.Players.LocalPlayer.Character.HumanoidRootPart.Position)
    FallbackTablePositions = {
        -- Vector3.new(0, 0, 0),
    },

    ------------------------------------------------------------
    -- Цвета GUI
    ------------------------------------------------------------
    Colors = {
        Background = Color3.fromRGB(24, 25, 30),
        Panel      = Color3.fromRGB(33, 35, 42),
        TitleBar   = Color3.fromRGB(18, 19, 23),
        Accent     = Color3.fromRGB(88, 101, 242),
        Text       = Color3.fromRGB(230, 232, 240),
        SubText    = Color3.fromRGB(150, 155, 170),
        Good       = Color3.fromRGB(67, 181, 129),
        Bad        = Color3.fromRGB(237, 66, 69),
        Warn       = Color3.fromRGB(250, 166, 26),
        Selected   = Color3.fromRGB(60, 70, 160),
        Input      = Color3.fromRGB(42, 44, 53),
    },
    LogMaxLines = 60,

    -- Автовыдача с сервера (панель + бот Playerok, папка server/ в репозитории)
    Server = {
        Url              = "http://127.0.0.1:8000", -- адрес сервера (меняется в GUI)
        Key              = "",                      -- ключ аккаунта из панели (вставляется в GUI)
        PollInterval     = 5,     -- сек между запросами к серверу
        InventoryEvery   = 60,    -- сек между отправками инвентаря на сервер
        BuyerJoinTimeout = 600,   -- сек ждать, пока покупатель зайдёт на сервер
        JobTimeout       = 1200,  -- сек на одну выдачу целиком (после этого заказ считается невыданным)
        SaveFile         = "autofruit_server.json", -- куда executor сохраняет адрес и ключ (writefile)
        Team             = "Pirates", -- какую команду выбирать при автозапуске ("Pirates" или "Marines")
        SwitchAfter      = 180,   -- сек: если не нашли сервер покупателя, просим его зайти к боту по ссылке
    },
}

----------------------------------------------------------------
-- 2. СЕРВИСЫ
----------------------------------------------------------------
local Players           = game:GetService("Players")
local ReplicatedStorage = game:GetService("ReplicatedStorage")
local TweenService      = game:GetService("TweenService")
local RunService        = game:GetService("RunService")
local UserInputService  = game:GetService("UserInputService")
local CoreGui           = game:GetService("CoreGui")

local LocalPlayer = Players.LocalPlayer
local HttpServiceT = game:GetService("HttpService")

-- Запомненные столы по местам (PlaceId): кнопка «Запомнить стол» + общий список с сервера.
-- Нужны там, где авто-поиск столов не срабатывает (например, в 3-м море карта прогружается частями).
local SavedTables = { file = "autofruit_tables.json", byPlace = {}, fromServer = {} }
do
    if type(readfile) == "function" and type(isfile) == "function" then
        local ok, exists = pcall(isfile, SavedTables.file)
        if ok and exists then
            local okR, raw = pcall(readfile, SavedTables.file)
            local okJ, data = pcall(function() return HttpServiceT:JSONDecode(raw) end)
            if okR and okJ and type(data) == "table" then SavedTables.byPlace = data end
        end
    end
end
function SavedTables.list()
    local out, seen = {}, {}
    local function add(p)
        if type(p) == "table" and tonumber(p[1]) and tonumber(p[2]) and tonumber(p[3]) then
            local v = Vector3.new(tonumber(p[1]), tonumber(p[2]), tonumber(p[3]))
            local key = ("%d:%d:%d"):format(v.X // 4, v.Y // 4, v.Z // 4)
            if not seen[key] then seen[key] = true; table.insert(out, v) end
        end
    end
    for _, p in ipairs(SavedTables.byPlace[tostring(game.PlaceId)] or {}) do add(p) end
    for _, p in ipairs(SavedTables.fromServer) do add(p) end
    return out
end
function SavedTables.remember(pos)
    local k = tostring(game.PlaceId)
    SavedTables.byPlace[k] = SavedTables.byPlace[k] or {}
    table.insert(SavedTables.byPlace[k], { math.floor(pos.X * 10) / 10, math.floor(pos.Y * 10) / 10, math.floor(pos.Z * 10) / 10 })
    if type(writefile) == "function" then
        pcall(writefile, SavedTables.file, HttpServiceT:JSONEncode(SavedTables.byPlace))
    end
end

----------------------------------------------------------------
-- 3. СОСТОЯНИЕ
----------------------------------------------------------------
local State = {
    IDLE       = "IDLE",
    GOTO_TABLE = "GOTO_TABLE",
    WAIT_BUYER = "WAIT_BUYER",
    TRADING    = "TRADING",
    DONE       = "DONE",
    ERROR      = "ERROR",
}

local Runtime = {
    state         = State.IDLE,
    running       = false,
    stopRequested = false,
    runId         = 0,          -- растёт при каждом Старт/Стоп, старые циклы по нему понимают, что пора выйти
    fruit         = nil,        -- имя выбранного фрукта
    buyer         = nil,        -- объект Player покупателя
    waitPerTable  = CONFIG.WaitPerTable,
    requirePayment = CONFIG.RequirePayment,
    currentTable  = nil,        -- { id, seats = {Seat,...}, position = Vector3, model = Instance? }
    mySeat        = nil,
    visited       = {},         -- id стола -> true (обход по кругу)
    attempts      = 0,
    lastError     = nil,
    lastResult    = nil,        -- "done" / "error" после окончания цикла (нужно режиму сервера)
    fruitCountBefore = 0,
}

-- Режим автовыдачи с сервера (секция 16.4)
local ServerMode = {
    enabled   = false,
    loopId    = 0,
    busy      = false,     -- сейчас выполняется заказ с сервера
    order     = nil,       -- { id, fruit, nick }
    lastInv   = 0,
    statusText = "",
    cancelled = false,     -- заказ сняли в панели
}

local Connections = {}     -- все подключения скрипта, отключаются в destroy()
local UI = {}              -- ссылки на элементы GUI
local selectedFruit = nil

-- Специальные "ошибки"-маркеры
local STOP_SIGNAL = { tag = "STOP" }               -- нажали Стоп
local function RetryError(msg) return { tag = "RETRY", msg = msg } end   -- можно повторить (смерть/телепорт)
local function FatalError(msg) return { tag = "FATAL", msg = msg } end   -- повторять бессмысленно

----------------------------------------------------------------
-- 4. ЛОГ И СТАТУС
----------------------------------------------------------------
local logLines = {}

local function timestamp()
    return os.date("%H:%M:%S")
end

local function refreshLogUI()
    if not UI.LogList then return end
    pcall(function()
        for _, child in ipairs(UI.LogList:GetChildren()) do
            if child:IsA("TextLabel") then child:Destroy() end
        end
        for i, line in ipairs(logLines) do
            local lbl = Instance.new("TextLabel")
            lbl.Name = "Line" .. i
            lbl.LayoutOrder = i
            lbl.BackgroundTransparency = 1
            lbl.Size = UDim2.new(1, -6, 0, 0)
            lbl.AutomaticSize = Enum.AutomaticSize.Y
            lbl.Font = Enum.Font.Code
            lbl.TextSize = 12
            lbl.TextWrapped = true
            lbl.TextXAlignment = Enum.TextXAlignment.Left
            lbl.TextColor3 = line.color or CONFIG.Colors.SubText
            lbl.Text = line.text
            lbl.Parent = UI.LogList
        end
        task.defer(function()
            pcall(function()
                UI.LogList.CanvasPosition = Vector2.new(0, math.max(0, UI.LogList.AbsoluteCanvasSize.Y))
            end)
        end)
    end)
end

local function log(text, color)
    local line = "[" .. timestamp() .. "] " .. tostring(text)
    print("[AutoFruit] " .. line)
    table.insert(logLines, { text = line, color = color })
    while #logLines > CONFIG.LogMaxLines do
        table.remove(logLines, 1)
    end
    refreshLogUI()
end

local function logError(text)
    warn("[AutoFruit] " .. tostring(text))
    log("ОШИБКА: " .. tostring(text), CONFIG.Colors.Bad)
end

local function setStatus(text, color)
    if UI.Status then
        pcall(function()
            UI.Status.Text = "Статус: " .. tostring(text)
            UI.Status.TextColor3 = color or CONFIG.Colors.Text
        end)
    end
end

local function setState(newState)
    Runtime.state = newState
    if UI.StateLabel then
        pcall(function() UI.StateLabel.Text = newState end)
    end
end

----------------------------------------------------------------
-- 5. ОЖИДАНИЯ С ПРОВЕРКОЙ ОСТАНОВКИ
----------------------------------------------------------------
-- Бросает STOP_SIGNAL, если нажали Стоп или запущен новый цикл
local function checkStop(myRunId)
    if Runtime.stopRequested or (myRunId and myRunId ~= Runtime.runId) then
        error(STOP_SIGNAL, 0)
    end
end

-- Пауза с проверкой стопа (task.wait мелкими шагами)
local function sleep(seconds, myRunId)
    local t0 = os.clock()
    repeat
        checkStop(myRunId)
        task.wait(math.min(CONFIG.PollInterval, math.max(0.03, seconds)))
    until os.clock() - t0 >= seconds
    checkStop(myRunId)
end

-- Ждёт, пока cond() вернёт truthy, не дольше timeout. Возвращает результат cond() или nil.
local function waitUntil(cond, timeout, myRunId, interval)
    local t0 = os.clock()
    interval = interval or CONFIG.PollInterval
    while os.clock() - t0 < timeout do
        checkStop(myRunId)
        local ok, res = pcall(cond)
        if ok and res then return res end
        task.wait(interval)
    end
    checkStop(myRunId)
    return nil
end

----------------------------------------------------------------
-- 6. ПЕРСОНАЖ
----------------------------------------------------------------
local function getCharacter()
    local char = LocalPlayer.Character
    if not char or not char.Parent then return nil end
    local hum = char:FindFirstChildOfClass("Humanoid")
    local hrp = char:FindFirstChild("HumanoidRootPart")
    if not hum or not hrp or hum.Health <= 0 then return nil end
    return char, hum, hrp
end

-- Ждём живого персонажа (после смерти/респавна)
local function waitForCharacter(myRunId, timeout)
    return waitUntil(function()
        local c = getCharacter()
        return c ~= nil
    end, timeout or 20, myRunId)
end

local function standUp()
    pcall(function()
        local _, hum = getCharacter()
        if hum then
            if hum.SeatPart then
                hum.Sit = false
                hum:ChangeState(Enum.HumanoidStateType.Jumping)
            end
        end
    end)
end

----------------------------------------------------------------
-- 7. REMOTE'Ы
----------------------------------------------------------------
local function getRemotesFolder()
    return ReplicatedStorage:FindFirstChild(CONFIG.RemotesFolder)
end

local function getRemote(name)
    if not name then return nil end
    local folder = getRemotesFolder()
    local r = folder and folder:FindFirstChild(name)
    if not r then
        -- иногда remote лежит прямо в ReplicatedStorage
        r = ReplicatedStorage:FindFirstChild(name, true)
    end
    return r
end

-- Универсальный вызов remote: RemoteFunction -> InvokeServer, RemoteEvent -> FireServer
local function callRemote(remote, ...)
    if not remote then return false, "remote не найден" end
    local args = table.pack(...)
    local ok, res = pcall(function()
        if remote:IsA("RemoteFunction") then
            return remote:InvokeServer(table.unpack(args, 1, args.n))
        elseif remote:IsA("RemoteEvent") then
            remote:FireServer(table.unpack(args, 1, args.n))
            return true
        else
            error("объект " .. remote:GetFullName() .. " не RemoteFunction/RemoteEvent")
        end
    end)
    return ok, res
end

-- Обёртка над CommF_ (ReplicatedStorage.Remotes.CommF_)
local function invokeComm(...)
    return callRemote(getRemote(CONFIG.CommRemote), ...)
end

----------------------------------------------------------------
-- 8. ИНВЕНТАРЬ
----------------------------------------------------------------
-- Является ли элемент инвентаря фруктом
local function isFruitItem(item, typ, name)
    if typ ~= nil then
        if CONFIG.FruitTypes[typ] then return true end
        if CONFIG.FruitTypeContains and tostring(typ):lower():find(CONFIG.FruitTypeContains, 1, true) then return true end
        return false
    end
    -- Type не задан: в списке, который отдаёт getInventoryFruits, все элементы — фрукты
    return item.__fromFruitsCommand == true or tostring(name):match("^(%a+)%-%1$") ~= nil
end

-- Разбор ответа сервера в { [имя] = количество }
local function parseInventory(inv, fromFruitsCommand)
    local fruits = {}
    if type(inv) ~= "table" then return fruits end
    for key, item in pairs(inv) do
        if type(item) == "table" then
            local name = item.Name or item.name
            local typ = item.Type or item.type
            if fromFruitsCommand then item.__fromFruitsCommand = true end
            if name and isFruitItem(item, typ, name) then
                local count = tonumber(item.Count or item.count or item.Amount or item.amount) or 1
                if count > 0 then
                    fruits[name] = (fruits[name] or 0) + count
                end
            end
        elseif type(key) == "string" and type(item) == "number" and fromFruitsCommand then
            -- формат { ["Flame-Flame"] = 2 }
            if item > 0 then fruits[key] = (fruits[key] or 0) + item end
        end
    end
    return fruits
end

local lastRawInventory = nil -- последний сырой ответ сервера (для диагностики)

-- Возвращает таблицу { [имя фрукта] = количество }
local function getFruitInventory()
    local fruits = {}

    -- Способ 1: CommF_:InvokeServer("getInventory") и запасные команды
    local commands = { CONFIG.InventoryCommand }
    for _, c in ipairs(CONFIG.InventoryCommandsFallback or {}) do table.insert(commands, c) end
    local diag = {}
    for i, cmd in ipairs(commands) do
        local ok, inv = invokeComm(cmd)
        if ok and type(inv) == "table" then
            lastRawInventory = { command = cmd, data = inv }
            fruits = parseInventory(inv, i > 1)
            if next(fruits) ~= nil then break end
            -- кратко запоминаем, что вернул сервер, чтобы показать в логе
            local n, sample = 0, nil
            for _, item in pairs(inv) do
                n += 1
                if not sample and type(item) == "table" then
                    sample = tostring(item.Type or item.type) .. "/" .. tostring(item.Name or item.name)
                end
            end
            table.insert(diag, cmd .. ": " .. n .. " эл." .. (sample and (", пример Type/Name=" .. sample) or ""))
        else
            table.insert(diag, cmd .. ": " .. (ok and ("тип " .. type(inv)) or ("ошибка " .. tostring(inv))))
        end
    end
    if next(fruits) == nil and #diag > 0 then
        log("Сервер: " .. table.concat(diag, "; "), CONFIG.Colors.Warn)
    end

    -- Способ 1.5: список "добавить в трейд" (PlayerGui.Main.Trade.Container.FrameAdd).
    -- Это ровно те фрукты, которые можно положить в трейд. Заполняется, когда трейд хоть раз открывался.
    if next(fruits) == nil then
        local node = LocalPlayer:FindFirstChild("PlayerGui")
        for _, part in ipairs(CONFIG.TradeGui.WindowPath) do node = node and node:FindFirstChild(part) end
        node = node and node:FindFirstChild(CONFIG.TradeGui.Container)
        node = node and node:FindFirstChild(CONFIG.TradeGui.Picker)
        node = node and node:FindFirstChild(CONFIG.TradeGui.ItemsFrame)
        if node then
            for _, c in ipairs(node:GetChildren()) do
                if c:IsA("GuiButton") and not CONFIG.TradeGui.SkipItems[c.Name] and c.Visible then
                    local title = c:FindFirstChild("Title")
                    local tl = title and title:FindFirstChildOfClass("TextLabel")
                    if tl and tl.Text ~= "" then
                        local internal = tl.Text .. "-" .. tl.Text
                        fruits[internal] = (fruits[internal] or 0) + 1
                    end
                end
            end
            if next(fruits) ~= nil then
                log("Фрукты взяты из списка трейда", CONFIG.Colors.SubText)
            end
        end
    end

    -- Способ 1.6: окно Items (только карточки внутри окна с заголовком "Items")
    if next(fruits) == nil then
        local pg = LocalPlayer:FindFirstChild("PlayerGui")
        local function insideItemsWindow(obj)
            local cur = obj.Parent
            local depth = 0
            while cur and not cur:IsA("ScreenGui") and depth < 12 do
                for _, ch in ipairs(cur:GetChildren()) do
                    local t = ch:IsA("TextLabel") and ch or ch:FindFirstChildOfClass("TextLabel")
                    if t and t.Text == "Items" then return true end
                end
                cur = cur.Parent
                depth += 1
            end
            return false
        end
        if pg then
            for _, d in ipairs(pg:GetDescendants()) do
                if d:IsA("TextLabel") and d.Text == "Blox Fruit" and d.Parent and insideItemsWindow(d) then
                    for _, sib in ipairs(d.Parent:GetDescendants()) do
                        if sib ~= d and sib:IsA("TextLabel") and sib.Text ~= "" and sib.Text ~= "Blox Fruit"
                            and sib.Text ~= "Permanent" and not sib.Text:match("^x?%d+$") and not sib.Text:match("^%$") then
                            local display = sib.Text
                            local internal = display:find("-", 1, true) and display or (display .. "-" .. display)
                            fruits[internal] = (fruits[internal] or 0) + 1
                            break
                        end
                    end
                end
            end
            if next(fruits) ~= nil then
                log("Фрукты прочитаны из окна Items (проверь список)", CONFIG.Colors.Warn)
            end
        end
    end

    -- Способ 2 (выкл. по умолчанию): физические фрукты в Backpack/Character
    if CONFIG.IncludeBackpackFruits then
        local containers = { LocalPlayer:FindFirstChildOfClass("Backpack"), LocalPlayer.Character }
        for _, cont in ipairs(containers) do
            if cont then
                for _, tool in ipairs(cont:GetChildren()) do
                    if tool:IsA("Tool") and (tool.Name:lower():find("fruit") or tool.Name:match("^(%a+)%-%1$")) then
                        fruits[tool.Name] = (fruits[tool.Name] or 0) + 1
                    end
                end
            end
        end
    end

    return fruits
end

local function getFruitCount(name)
    local inv = getFruitInventory()
    return inv[name] or 0
end

----------------------------------------------------------------
-- 9. ПОИСК ПОКУПАТЕЛЯ
----------------------------------------------------------------
-- Возвращает player или nil, errText
local function findPlayerByName(query)
    query = tostring(query or ""):gsub("^%s+", ""):gsub("%s+$", "")
    if query == "" then return nil, "Введите ник покупателя" end
    local q = query:lower()

    local exact, partial = {}, {}
    for _, p in ipairs(Players:GetPlayers()) do
        if p ~= LocalPlayer then
            local un, dn = p.Name:lower(), p.DisplayName:lower()
            if un == q or dn == q then
                table.insert(exact, p)
            elseif un:find(q, 1, true) or dn:find(q, 1, true) then
                table.insert(partial, p)
            end
        end
    end

    -- Точное совпадение по Username важнее DisplayName
    for _, p in ipairs(exact) do
        if p.Name:lower() == q then return p end
    end
    if #exact == 1 then return exact[1] end
    local list = (#exact > 1) and exact or partial
    if #list == 1 then return list[1] end
    if #list == 0 then return nil, "Игрок \"" .. query .. "\" не найден на сервере" end

    local names = {}
    for _, p in ipairs(list) do
        table.insert(names, p.Name .. " (" .. p.DisplayName .. ")")
    end
    return nil, "Несколько совпадений, уточните ник: " .. table.concat(names, ", ")
end

local function isBuyerOnServer()
    return Runtime.buyer ~= nil and Runtime.buyer.Parent == Players
end

----------------------------------------------------------------
-- 10. ТОРГОВЫЕ СТОЛЫ
----------------------------------------------------------------
local function lowerHasAny(str, keywords)
    str = tostring(str or ""):lower()
    for _, k in ipairs(keywords) do
        if str:find(k:lower(), 1, true) then return true end
    end
    return false
end

local function isSeat(inst)
    return inst:IsA("Seat") or inst:IsA("VehicleSeat")
end

-- Ищет ближайшего предка-модель, у которого имя содержит ключевое слово
local function findTableAncestor(inst)
    local cur = inst.Parent
    while cur and cur ~= workspace do
        if lowerHasAny(cur.Name, CONFIG.Tables.NameKeywords) then return cur end
        cur = cur.Parent
    end
    return nil
end

-- Есть ли рядом с сиденьем ProximityPrompt про трейд
local function hasTradePrompt(seat)
    -- смотрим сам стол и пару уровней выше: в разных морях подсказка «Trade» лежит на разной глубине
    local node = seat.Parent
    for _ = 1, 3 do
        if not node or node == workspace then return false end
        for _, d in ipairs(node:GetDescendants()) do
            if d:IsA("ProximityPrompt") then
                if lowerHasAny(d.ActionText, CONFIG.Tables.PromptKeywords)
                    or lowerHasAny(d.ObjectText, CONFIG.Tables.PromptKeywords)
                    or lowerHasAny(d.Name, CONFIG.Tables.PromptKeywords) then
                    return true
                end
            end
        end
        node = node.Parent
    end
    return false
end

-- Группирует сиденья в столы: сиденья одного предка или стоящие рядом
local function groupSeats(seats, keyFn)
    local groups = {}
    local byKey = {}
    for _, seat in ipairs(seats) do
        local key = keyFn(seat)
        local g = key and byKey[key]
        if not g then
            -- ищем близкую группу по расстоянию
            for _, other in ipairs(groups) do
                if (other.position - seat.Position).Magnitude <= CONFIG.Tables.SeatsMaxGap and #other.seats < 2 and not key then
                    g = other
                    break
                end
            end
        end
        if not g then
            g = { seats = {}, position = seat.Position, model = key }
            table.insert(groups, g)
            if key then byKey[key] = g end
        end
        table.insert(g.seats, seat)
        -- центр стола = среднее сидений
        local sum = Vector3.zero
        for _, s in ipairs(g.seats) do sum += s.Position end
        g.position = sum / #g.seats
    end
    return groups
end

local function makeTableId(t)
    -- id стабилен между пересканированиями: округлённая позиция
    local p = t.position
    return string.format("%d_%d_%d", math.floor(p.X / 4 + 0.5), math.floor(p.Y / 4 + 0.5), math.floor(p.Z / 4 + 0.5))
end

--[[
    getTradeTables()
    Возвращает список столов: { { id, seats = {Seat, Seat}, position = Vector3, model = Instance|nil, fallback = bool } }
    Порядок поиска:
      1) явные папки из CONFIG.Tables.FolderPaths;
      2) все Seat/VehicleSeat, у которых предок называется *trade* или рядом ProximityPrompt про трейд;
      3) запасные координаты CONFIG.FallbackTablePositions (сиденья ищутся рядом после прилёта).
]]
local function getTradeTables()
    local result = {}

    -- 1) Явные папки
    for _, path in ipairs(CONFIG.Tables.FolderPaths) do
        local node = workspace
        for _, part in ipairs(path) do
            node = node and node:FindFirstChild(part)
        end
        if node then
            local seats = {}
            for _, d in ipairs(node:GetDescendants()) do
                if isSeat(d) then table.insert(seats, d) end
            end
            if #seats > 0 then
                local groups = groupSeats(seats, function(seat)
                    -- стол = прямой потомок папки, в котором лежит сиденье
                    local cur = seat
                    while cur.Parent and cur.Parent ~= node do cur = cur.Parent end
                    return cur
                end)
                for _, g in ipairs(groups) do table.insert(result, g) end
            end
        end
    end

    -- 2) Авто-поиск
    if #result == 0 then
        local seats = {}
        for _, d in ipairs(workspace:GetDescendants()) do
            if isSeat(d) then
                local anc = findTableAncestor(d)
                if anc or hasTradePrompt(d) then
                    table.insert(seats, d)
                end
            end
        end
        if #seats > 0 then
            local groups = groupSeats(seats, function(seat)
                return findTableAncestor(seat) or seat.Parent
            end)
            for _, g in ipairs(groups) do table.insert(result, g) end
        end
    end

    -- Оставляем только столы, у которых хотя бы 2 сиденья (на одно садимся мы, на другое покупатель)
    local filtered = {}
    for _, t in ipairs(result) do
        if #t.seats >= 2 then
            t.id = makeTableId(t)
            table.insert(filtered, t)
        end
    end

    -- 3) Запасные координаты (только если не нашли ничего)
    if #filtered == 0 then
        local positions = {}
        for _, pos in ipairs(CONFIG.FallbackTablePositions) do table.insert(positions, pos) end
        for _, pos in ipairs(SavedTables.list()) do table.insert(positions, pos) end
        for _, pos in ipairs(positions) do
            local t = { seats = {}, position = pos, fallback = true }
            t.id = makeTableId(t)
            table.insert(filtered, t)
        end
    end

    return filtered
end

-- После прилёта к запасной координате ищем реальные сиденья вокруг
local function resolveSeatsNear(position)
    local seats = {}
    for _, d in ipairs(workspace:GetDescendants()) do
        if isSeat(d) and (d.Position - position).Magnitude <= CONFIG.Tables.FallbackSearchRadius then
            table.insert(seats, d)
        end
    end
    table.sort(seats, function(a, b)
        return (a.Position - position).Magnitude < (b.Position - position).Magnitude
    end)
    local out = {}
    for i = 1, math.min(2, #seats) do out[i] = seats[i] end
    return out
end

local function isTableFree(t)
    if t.fallback and #t.seats == 0 then return true end -- не знаем, проверим на месте
    local free = 0
    for _, s in ipairs(t.seats) do
        if s.Parent == nil then
            free = free + 1 -- стол далеко и не прогружен: проверим на месте
        elseif s.Occupant == nil then
            free = free + 1
        else
            local p = Players:GetPlayerFromCharacter(s.Occupant.Parent)
            if p ~= Runtime.buyer then return false end -- там сидит чужой
        end
    end
    return free >= 1
end

-- Выбирает ближайший свободный стол, на котором ещё не были в этом круге
local function pickNextTable()
    local tables = getTradeTables()
    if #tables == 0 then
        return nil, "Торговые столы не найдены. Встань у торгового стола и нажми «Запомнить стол» в окне скрипта (один раз на каждое море)"
    end

    local _, _, hrp = getCharacter()
    local myPos = hrp and hrp.Position or Vector3.zero

    local function collect()
        local cands = {}
        for _, t in ipairs(tables) do
            if not Runtime.visited[t.id] and isTableFree(t) then
                table.insert(cands, t)
            end
        end
        table.sort(cands, function(a, b)
            return (a.position - myPos).Magnitude < (b.position - myPos).Magnitude
        end)
        return cands
    end

    local cands = collect()
    if #cands == 0 then
        -- Все обойдены (или заняты): начинаем новый круг
        log("Все столы обойдены, начинаю новый круг", CONFIG.Colors.SubText)
        Runtime.visited = {}
        if Runtime.currentTable then
            Runtime.visited[Runtime.currentTable.id] = true -- не садиться сразу на тот же
        end
        cands = collect()
        if #cands == 0 then
            Runtime.visited = {}
            cands = collect()
        end
    end
    if #cands == 0 then return nil, "Нет свободных столов (все заняты)", true end
    -- Если покупатель уже сидит за каким-то столом, садимся к нему
    for _, t in ipairs(cands) do
        for _, s in ipairs(t.seats) do
            if s.Parent and s.Occupant and Players:GetPlayerFromCharacter(s.Occupant.Parent) == Runtime.buyer then
                return t
            end
        end
    end
    return cands[1]
end

----------------------------------------------------------------
-- 11. ПЕРЕМЕЩЕНИЕ
----------------------------------------------------------------
local noclipConn = nil

local function setNoclip(enabled)
    if noclipConn then
        noclipConn:Disconnect()
        noclipConn = nil
    end
    if enabled then
        noclipConn = RunService.Stepped:Connect(function()
            local char = LocalPlayer.Character
            if not char then return end
            for _, part in ipairs(char:GetDescendants()) do
                if part:IsA("BasePart") and part.CanCollide then
                    part.CanCollide = false
                end
            end
        end)
    end
end

-- Ожидание прогрузки области вокруг точки (StreamingEnabled)
local function waitForStreaming(position, myRunId)
    if workspace.StreamingEnabled then
        pcall(function()
            LocalPlayer:RequestStreamAroundAsync(position, CONFIG.StreamTimeout)
        end)
    end
    checkStop(myRunId)
end

--[[
    Плавный полёт к точке отрезками по CONFIG.SegmentLength.
    Между отрезками проверяет: стоп, смерть, телепорт.
]]
local function flyTo(targetPos, myRunId)
    local char, hum, hrp = getCharacter()
    if not char then error(RetryError("Персонаж не найден (умер?)"), 0) end

    standUp()
    setNoclip(true)

    local activeTween = nil
    local okFly, errFly = pcall(function()
        local startChar = char
        while true do
            checkStop(myRunId)
            local c, h, root = getCharacter()
            if not c or c ~= startChar then error(RetryError("Персонаж умер во время полёта"), 0) end

            local from = root.Position
            local delta = targetPos - from
            local dist = delta.Magnitude
            if dist < 3 then break end

            local stepLen = math.min(dist, CONFIG.SegmentLength)
            local stepTarget = from + delta.Unit * stepLen
            local duration = stepLen / CONFIG.FlySpeed

            -- подгружаем область впереди
            if workspace.StreamingEnabled then
                task.spawn(function()
                    pcall(function() LocalPlayer:RequestStreamAroundAsync(stepTarget, 2) end)
                end)
            end

            root.AssemblyLinearVelocity = Vector3.zero
            local look = (Vector3.new(targetPos.X, from.Y, targetPos.Z) - from)
            local cf = (look.Magnitude > 0.1) and CFrame.lookAt(stepTarget, stepTarget + look.Unit) or CFrame.new(stepTarget)
            activeTween = TweenService:Create(root, TweenInfo.new(duration, Enum.EasingStyle.Linear), { CFrame = cf })
            activeTween:Play()

            local t0 = os.clock()
            while activeTween.PlaybackState == Enum.PlaybackState.Playing do
                checkStop(myRunId)
                if not root.Parent or h.Health <= 0 then
                    error(RetryError("Персонаж умер во время полёта"), 0)
                end
                root.AssemblyLinearVelocity = Vector3.zero
                if os.clock() - t0 > duration + 3 then break end
                task.wait(0.03)
            end

            -- проверка телепорта: после отрезка мы должны быть рядом с stepTarget
            if (root.Position - stepTarget).Magnitude > CONFIG.TeleportDetectDist then
                error(RetryError("Персонажа телепортировало во время полёта"), 0)
            end
            task.wait(CONFIG.SegmentPause)
        end
    end)

    if activeTween then pcall(function() activeTween:Cancel() end) end
    setNoclip(false)
    if not okFly then error(errFly, 0) end
end

-- Попытка сесть на конкретное сиденье. Возвращает true, если сели.
local function sitOnSeat(seat, myRunId)
    local char, hum, hrp = getCharacter()
    if not char then error(RetryError("Персонаж не найден"), 0) end
    if seat.Occupant and seat.Occupant ~= hum then return false end

    local function seated()
        local _, h = getCharacter()
        return h and h.SeatPart == seat
    end

    -- Подлетаем вплотную
    pcall(function()
        hrp.AssemblyLinearVelocity = Vector3.zero
        hrp.CFrame = seat.CFrame * CFrame.new(0, 2.5, 0)
    end)
    task.wait(0.15)
    if seated() then return true end

    -- Способ 1: ProximityPrompt у сиденья (если есть)
    if type(fireproximityprompt) == "function" then
        for _, d in ipairs((seat.Parent or seat):GetDescendants()) do
            if d:IsA("ProximityPrompt") and d.Enabled then
                local pp = d.Parent
                local near = pp and pp:IsA("BasePart") and (pp.Position - seat.Position).Magnitude < 6
                if near or d.Parent == seat then
                    pcall(fireproximityprompt, d)
                    if waitUntil(seated, 1.5, myRunId) then return true end
                end
            end
        end
    end

    -- Способ 2: Seat:Sit(humanoid)
    pcall(function() seat:Sit(hum) end)
    if waitUntil(seated, 1, myRunId) then return true end

    -- Способ 3: firetouchinterest (сиденье сажает при касании)
    if type(firetouchinterest) == "function" then
        pcall(function()
            firetouchinterest(hrp, seat, 0)
            task.wait(0.05)
            firetouchinterest(hrp, seat, 1)
        end)
        if waitUntil(seated, 1, myRunId) then return true end
    end

    -- Способ 4: просто опуститься на сиденье
    pcall(function()
        hum.Sit = false
        hrp.CFrame = seat.CFrame * CFrame.new(0, 1.5, 0)
    end)
    return waitUntil(seated, CONFIG.SitTimeout, myRunId) and true or false
end

----------------------------------------------------------------
-- 12. ОКНО ТРЕЙДА (PlayerGui.Main.Trade)
----------------------------------------------------------------
local function isGuiVisible(obj)
    local cur = obj
    while cur and cur:IsA("GuiObject") do
        if not cur.Visible then return false end
        cur = cur.Parent
    end
    if cur and cur:IsA("ScreenGui") and not cur.Enabled then return false end
    return true
end

-- "Tiger-Tiger" -> "Tiger" (так фрукт подписан в окне трейда)
local function fruitDisplayName(fruit)
    fruit = tostring(fruit or "")
    return fruit:match("^(.-)%-") or fruit
end

local function sameName(a, b)
    return tostring(a or ""):lower() == tostring(b or ""):lower()
end

-- Открытое окно трейда или nil
local function getTradeWindow()
    local node = LocalPlayer:FindFirstChild("PlayerGui")
    for _, part in ipairs(CONFIG.TradeGui.WindowPath) do
        node = node and node:FindFirstChild(part)
    end
    if node and node:IsA("GuiObject") and isGuiVisible(node) then return node end
    return nil
end

local function isTradeOpen()
    return getTradeWindow() ~= nil
end

-- Возвращает mySide, theirSide, theirName
local function getTradeSides(win)
    local cont = win and win:FindFirstChild(CONFIG.TradeGui.Container)
    if not cont then return nil, nil, nil end
    local mySide, theirSide, theirName
    for _, side in ipairs(cont:GetChildren()) do
        if side:IsA("Frame") and side.Name ~= CONFIG.TradeGui.Picker then
            local lbl = side:FindFirstChildOfClass("TextLabel")
            if lbl and side:FindFirstChild(CONFIG.TradeGui.ItemsFrame) then
                if sameName(lbl.Text, LocalPlayer.Name) or sameName(lbl.Text, LocalPlayer.DisplayName) then
                    mySide = side
                else
                    theirSide = side
                    theirName = lbl.Text
                end
            end
        end
    end
    return mySide, theirSide, theirName
end

-- Имена предметов на стороне (только видимые карточки)
local function readSideItems(side)
    local items = {}
    local frame = side and side:FindFirstChild(CONFIG.TradeGui.ItemsFrame)
    if not frame then return items end
    for _, c in ipairs(frame:GetChildren()) do
        if c:IsA("GuiButton") and not CONFIG.TradeGui.SkipItems[c.Name] and c.Visible then
            local title = c:FindFirstChild("Title")
            local tl = title and title:FindFirstChildOfClass("TextLabel")
            table.insert(items, tl and tl.Text or ("<" .. c.Name .. ">"))
        end
    end
    return items
end

local function getInfoChild(win, name)
    local info = win and win:FindFirstChild(CONFIG.TradeGui.Info)
    return info and info:FindFirstChild(name)
end

--[[
    readTradeState() -> {
        open, partnerName, partners = {Player},
        myTexts, theirTexts (имена предметов), mySideFound, theirSideFound,
        readyCount (сколько сторон "готово"), bottom (текст BottomTitle)
    }
]]
local function readTradeState()
    local st = { open = false, partners = {}, myTexts = {}, theirTexts = {}, mySideFound = false, theirSideFound = false, readyCount = 0, bottom = "" }
    local win = getTradeWindow()
    if not win then return st end
    st.open = true
    local mySide, theirSide, theirName = getTradeSides(win)
    st.mySideFound = mySide ~= nil
    st.theirSideFound = theirSide ~= nil
    st.partnerName = theirName
    if theirName then
        for _, p in ipairs(Players:GetPlayers()) do
            if p ~= LocalPlayer and (sameName(p.Name, theirName) or sameName(p.DisplayName, theirName)) then
                table.insert(st.partners, p)
            end
        end
    end
    st.myTexts = readSideItems(mySide)
    st.theirTexts = readSideItems(theirSide)
    for _, n in ipairs(CONFIG.TradeGui.ReadyLabels) do
        local l = getInfoChild(win, n)
        if l and l:IsA("TextLabel") and not l.Text:lower():find(CONFIG.TradeGui.NotReadyText, 1, true) and l.Text ~= "" then
            st.readyCount += 1
        end
    end
    local bt = win:FindFirstChild(CONFIG.TradeGui.BottomTitle)
    st.bottom = bt and bt.Text or ""

    -- Разница ценности. Сначала из BottomTitle: "Value difference: 100% (Max. 40%)"
    local diff = tonumber(st.bottom:match("[Dd]ifference:%s*([%d%.]+)%%"))
    local maxv = tonumber(st.bottom:match("[Mm]ax%.?%s*([%d%.]+)%%")) or CONFIG.ValueMaxDefault
    -- Запасной расчёт по Value1/Value2 ("Value: $80,000")
    local function money(name)
        local l = getInfoChild(win, name)
        if not l or not l:IsA("TextLabel") then return nil end
        local digits = l.Text:gsub("[^%d]", "")
        return tonumber(digits)
    end
    local v1, v2 = money("Value1"), money("Value2")
    st.value1, st.value2 = v1, v2
    if not diff and v1 and v2 then
        local hi = math.max(v1, v2)
        diff = (hi > 0) and (math.abs(v1 - v2) / hi * 100) or 0
    end
    st.valueDiff, st.valueMax = diff, maxv
    return st
end

-- Нажатие на кнопку GUI: firesignal → getconnections → VirtualInputManager (реальный клик)
local function clickGuiButton(btn)
    if not btn then return false end
    local fired = false
    local signals = { "MouseButton1Click", "Activated", "MouseButton1Down", "MouseButton1Up" }
    if type(firesignal) == "function" then
        for _, sig in ipairs(signals) do
            local ok = pcall(function() firesignal(btn[sig]) end)
            if ok and sig == "MouseButton1Click" then fired = true end
        end
    end
    if not fired and type(getconnections) == "function" then
        pcall(function()
            for _, sig in ipairs(signals) do
                for _, c in ipairs(getconnections(btn[sig])) do
                    pcall(function() c:Fire() end)
                    fired = true
                end
            end
        end)
    end
    if not fired then
        pcall(function()
            local vim = game:GetService("VirtualInputManager")
            local inset = game:GetService("GuiService"):GetGuiInset()
            local pos = btn.AbsolutePosition + btn.AbsoluteSize / 2 + inset
            vim:SendMouseButtonEvent(pos.X, pos.Y, 0, true, game, 0)
            task.wait(0.05)
            vim:SendMouseButtonEvent(pos.X, pos.Y, 0, false, game, 0)
            fired = true
        end)
    end
    return fired
end

----------------------------------------------------------------
-- 13. TradeAPI — ОДНО МЕСТО ДЛЯ ВСЕХ ДЕЙСТВИЙ В ТРЕЙДЕ
----------------------------------------------------------------
local TradeAPI = {}

local function tradeRemoteCall(cmd, ...)
    if not CONFIG.UseTradeRemote or not cmd then return false end
    local ok, res = callRemote(getRemote(CONFIG.TradeRemote), cmd, ...)
    if not ok then log("Trade remote '" .. tostring(cmd) .. "': " .. tostring(res), CONFIG.Colors.Warn) end
    return ok
end

function TradeAPI.request(player)
    return false -- в Blox Fruits трейд открывается сам, когда двое сели за стол
end

-- Список фруктов в окне добавления (имена)
function TradeAPI.pickerNames()
    local win = getTradeWindow()
    local cont = win and win:FindFirstChild(CONFIG.TradeGui.Container)
    local picker = cont and cont:FindFirstChild(CONFIG.TradeGui.Picker)
    local frame = picker and picker:FindFirstChild(CONFIG.TradeGui.ItemsFrame)
    local names, buttons = {}, {}
    if frame then
        for _, c in ipairs(frame:GetChildren()) do
            if c:IsA("GuiButton") and not CONFIG.TradeGui.SkipItems[c.Name] and c.Visible then
                local title = c:FindFirstChild("Title")
                local tl = title and title:FindFirstChildOfClass("TextLabel")
                if tl then
                    table.insert(names, tl.Text)
                    buttons[tl.Text:lower()] = c
                end
            end
        end
    end
    return names, buttons, picker
end

function TradeAPI.addFruit(fruitName)
    local display = fruitDisplayName(fruitName)
    if tradeRemoteCall(CONFIG.TradeCommands.AddFruit, fruitName) then return true end

    local win = getTradeWindow()
    local mySide = win and select(1, getTradeSides(win))
    local addBtn = mySide and mySide:FindFirstChild(CONFIG.TradeGui.ItemsFrame)
    addBtn = addBtn and addBtn:FindFirstChild(CONFIG.TradeGui.AddButton)
    if not addBtn then
        log("Кнопка '+' в моей стороне трейда не найдена", CONFIG.Colors.Bad)
        return false
    end

    -- открываем список своих фруктов
    clickGuiButton(addBtn)
    local t0 = os.clock()
    local btn, names
    repeat
        task.wait(0.2)
        local _, buttons, picker = TradeAPI.pickerNames()
        names = select(1, TradeAPI.pickerNames())
        btn = buttons[display:lower()]
        if not btn and picker and not picker.Visible and os.clock() - t0 > 1 then
            clickGuiButton(addBtn) -- повторный клик, если список не открылся
        end
    until btn or os.clock() - t0 > 4

    if not btn then
        log("В списке трейда нет '" .. display .. "'. Доступно: " .. table.concat(names or {}, ", "), CONFIG.Colors.Bad)
        return false
    end
    clickGuiButton(btn)
    return true
end

function TradeAPI.accept()
    tradeRemoteCall(CONFIG.TradeCommands.Accept)
    return clickGuiButton(getInfoChild(getTradeWindow(), CONFIG.TradeGui.Accept))
end

function TradeAPI.cancel()
    tradeRemoteCall(CONFIG.TradeCommands.Cancel)
    local win = getTradeWindow()
    if win then
        return clickGuiButton(getInfoChild(win, CONFIG.TradeGui.Cancel))
    end
    return true
end

----------------------------------------------------------------
-- 14. ПРОВЕРКИ БЕЗОПАСНОСТИ ТРЕЙДА
----------------------------------------------------------------
-- Совпадает ли собеседник с покупателем? "ok" | "mismatch" | "unknown"
local function verifyPartner(st)
    if not st.partnerName or st.partnerName == "" then return "unknown" end
    local b = Runtime.buyer
    if b and (sameName(st.partnerName, b.Name) or sameName(st.partnerName, b.DisplayName)) then
        -- DisplayName может совпасть у разных игроков: если на сервере есть другой игрок с таким же
        -- Username/DisplayName — считаем это несовпадением
        for _, p in ipairs(st.partners) do
            if p ~= b then return "mismatch" end
        end
        return "ok"
    end
    return "mismatch"
end

-- Кто сидит на другом сиденье нашего стола
local function getTablePartnerBySeat()
    local t = Runtime.currentTable
    if not t then return nil end
    for _, s in ipairs(t.seats) do
        if s ~= Runtime.mySeat and s.Occupant then
            return Players:GetPlayerFromCharacter(s.Occupant.Parent)
        end
    end
    return nil
end

-- В моей стороне ровно наш фрукт?
local function myOfferHasFruit(st)
    local display = fruitDisplayName(Runtime.fruit)
    for _, t in ipairs(st.myTexts) do
        if sameName(t, display) then return true end
    end
    return false
end

-- Есть ли в моей стороне что-то кроме одного нашего фрукта
local function myOfferHasExtra(st)
    local display = fruitDisplayName(Runtime.fruit)
    local mine = 0
    for _, t in ipairs(st.myTexts) do
        if sameName(t, display) then
            mine += 1
            if mine > 1 then return true, t .. " (второй экземпляр)" end
        else
            return true, t
        end
    end
    return false
end

local function theirOfferNonEmpty(st)
    return #st.theirTexts > 0
end

----------------------------------------------------------------
-- 15. МАШИНА СОСТОЯНИЙ
----------------------------------------------------------------
local Handlers = {}

-- GOTO_TABLE: выбрать стол, долететь, сесть
Handlers[State.GOTO_TABLE] = function(myRunId)
    if not isBuyerOnServer() then error(FatalError("Покупатель вышел с сервера"), 0) end
    if not waitForCharacter(myRunId, 20) then error(RetryError("Персонаж не появился"), 0) end

    standUp()
    local t, err, allBusy = pickNextTable()
    if not t and allBusy then
        -- Все столы заняты: ждём, пока какой-нибудь освободится, и только потом садимся
        log("Все столы заняты, жду, пока один освободится", CONFIG.Colors.Warn)
        local t0 = os.clock()
        while not t and os.clock() - t0 < CONFIG.Tables.WaitFreeTimeout do
            checkStop(myRunId)
            if not isBuyerOnServer() then error(FatalError("Покупатель вышел с сервера"), 0) end
            setStatus(("Все столы заняты, жду свободный (%d c)"):format(math.ceil(CONFIG.Tables.WaitFreeTimeout - (os.clock() - t0))),
                CONFIG.Colors.Warn)
            sleep(2, myRunId)
            Runtime.visited = {}
            t, err, allBusy = pickNextTable()
        end
        if t then log("Освободился стол " .. t.id, CONFIG.Colors.Good) end
    end
    if not t then
        if allBusy then err = "Все столы заняты дольше " .. math.floor(CONFIG.Tables.WaitFreeTimeout / 60) .. " мин" end
        error(FatalError(err), 0)
    end

    Runtime.currentTable = t
    Runtime.visited[t.id] = true
    setStatus("Лечу к столу " .. t.id, CONFIG.Colors.Accent)
    log("Лечу к столу " .. t.id .. (t.fallback and " (запасная координата)" or ""))

    waitForStreaming(t.position, myRunId)
    flyTo(t.position + Vector3.new(0, CONFIG.FlyHeightOffset, 0), myRunId)

    -- Ждём, пока сиденья прогрузятся (стриминг) / найдём их для запасных координат
    if t.fallback or #t.seats == 0 then
        local seats = waitUntil(function()
            local s = resolveSeatsNear(t.position)
            return (#s >= 2) and s or nil
        end, CONFIG.StreamTimeout, myRunId)
        if not seats then
            log("У стола " .. t.id .. " не найдено сидений, следующий", CONFIG.Colors.Warn)
            return State.GOTO_TABLE
        end
        t.seats = seats
    else
        local loaded = waitUntil(function()
            for _, s in ipairs(t.seats) do
                if not s.Parent then return false end
            end
            return true
        end, CONFIG.StreamTimeout, myRunId)
        if not loaded then
            log("Стол " .. t.id .. " не прогрузился, следующий", CONFIG.Colors.Warn)
            return State.GOTO_TABLE
        end
    end

    -- Стол заняли, пока летели?
    local freeSeat = nil
    local otherBusyByStranger = false
    for _, s in ipairs(t.seats) do
        if s.Occupant == nil then
            freeSeat = freeSeat or s
        else
            local p = Players:GetPlayerFromCharacter(s.Occupant.Parent)
            if p ~= Runtime.buyer then otherBusyByStranger = true end
        end
    end
    if not freeSeat or otherBusyByStranger then
        log("Стол " .. t.id .. " занят, ищу другой", CONFIG.Colors.Warn)
        return State.GOTO_TABLE
    end

    if not sitOnSeat(freeSeat, myRunId) then
        log("Не удалось сесть за стол " .. t.id .. ", ищу другой", CONFIG.Colors.Warn)
        return State.GOTO_TABLE
    end

    Runtime.mySeat = freeSeat
    log("Сел за стол " .. t.id, CONFIG.Colors.Good)
    return State.WAIT_BUYER
end

-- WAIT_BUYER: ждать покупателя за этим столом
Handlers[State.WAIT_BUYER] = function(myRunId)
    local t0 = os.clock()
    local limit = Runtime.waitPerTable
    while os.clock() - t0 < limit do
        checkStop(myRunId)

        if not isBuyerOnServer() then error(FatalError("Покупатель вышел с сервера"), 0) end

        local char, hum = getCharacter()
        if not char then error(RetryError("Персонаж умер во время ожидания"), 0) end
        if hum.SeatPart ~= Runtime.mySeat then
            error(RetryError("Меня подняли со стола (телепорт/толчок)"), 0)
        end

        local left = math.ceil(limit - (os.clock() - t0))
        setStatus(("Жду %s за столом %s (%d c)"):format(Runtime.buyer.Name, Runtime.currentTable.id, left), CONFIG.Colors.Accent)

        local partner = getTablePartnerBySeat()
        if partner == Runtime.buyer then
            log("Покупатель " .. partner.Name .. " сел за стол", CONFIG.Colors.Good)
            return State.TRADING
        elseif partner ~= nil then
            -- Чужой сел за наш стол: если открылся трейд с ним — отменяем и уходим
            log("За стол сел посторонний: " .. partner.Name .. ", ухожу", CONFIG.Colors.Warn)
            if isTradeOpen() then TradeAPI.cancel() end
            standUp()
            return State.GOTO_TABLE
        end

        -- Окно трейда открылось без покупателя за столом — подозрительно, закрываем
        if isTradeOpen() then
            local st = readTradeState()
            if verifyPartner(st) == "mismatch" then
                log("Открылся трейд не с покупателем — отменяю", CONFIG.Colors.Bad)
                TradeAPI.cancel()
            end
        end

        task.wait(CONFIG.PollInterval)
    end

    log("Покупатель не сел за " .. limit .. " c, меняю стол", CONFIG.Colors.Warn)
    standUp()
    return State.GOTO_TABLE
end

-- TRADING: открыть трейд, положить фрукт, проверить, подтвердить
Handlers[State.TRADING] = function(myRunId)
    local tradeStart = os.clock()
    -- Количество по инвентарю (может быть 0, если инвентарь не читается: тогда наличие
    -- проверяется по списку фруктов в самом окне трейда)
    Runtime.fruitCountBefore = getFruitCount(Runtime.fruit)

    local function abort(reason, nextState)
        log(reason, CONFIG.Colors.Bad)
        if nextState == State.ERROR then Runtime.lastError = reason end
        pcall(TradeAPI.cancel)
        standUp()
        return nextState or State.GOTO_TABLE
    end

    -- Покупатель всё ещё за столом?
    local function buyerStillSeated()
        return getTablePartnerBySeat() == Runtime.buyer
    end

    -- 1) Открыть трейд (в Blox Fruits обычно открывается сам, когда оба сели)
    setStatus("Открываю трейд с " .. Runtime.buyer.Name, CONFIG.Colors.Accent)
    if not isTradeOpen() then
        TradeAPI.request(Runtime.buyer)
    end
    local opened = waitUntil(function()
        if not buyerStillSeated() then return "left" end
        return isTradeOpen() and "open" or nil
    end, CONFIG.TradeOpenTimeout, myRunId)
    if opened ~= "open" then
        return abort(opened == "left" and "Покупатель встал со стола до открытия трейда" or "Окно трейда не открылось", State.WAIT_BUYER)
    end
    log("Окно трейда открыто")

    -- 2) Проверка собеседника
    local st = readTradeState()
    local pv = verifyPartner(st)
    if pv == "mismatch" then
        local names = {}
        for _, p in ipairs(st.partners) do table.insert(names, p.Name) end
        return abort("Собеседник в трейде не покупатель (" .. table.concat(names, ", ") .. ") — отмена")
    elseif pv == "unknown" then
        if CONFIG.StrictPartnerCheck then
            return abort("Не удалось прочитать ник собеседника в окне трейда — отмена (StrictPartnerCheck). Проверь CONFIG.TradeGui", State.ERROR)
        end
        log("Ник в окне не прочитан, опираюсь на проверку сиденья", CONFIG.Colors.Warn)
    end
    if not buyerStillSeated() then return abort("Покупатель ушёл со стола", State.WAIT_BUYER) end

    -- 3) Кладём фрукт
    setStatus("Кладу " .. Runtime.fruit .. " в окно трейда", CONFIG.Colors.Accent)
    TradeAPI.addFruit(Runtime.fruit)
    local placed = waitUntil(function()
        return myOfferHasFruit(readTradeState())
    end, 5, myRunId)
    if not placed then
        if CONFIG.StrictItemCheck then
            return abort("Не удалось убедиться, что " .. Runtime.fruit .. " лежит в окне — отмена (StrictItemCheck)", State.ERROR)
        end
        log("Фрукт в окне не распознан, продолжаю (StrictItemCheck выкл.)", CONFIG.Colors.Warn)
    else
        log("Фрукт " .. Runtime.fruit .. " в окне трейда", CONFIG.Colors.Good)
    end
    local extra, extraName = myOfferHasExtra(readTradeState())
    if extra then
        return abort("В моём окне лишний предмет (" .. tostring(extraName) .. ") — отмена")
    end

    -- 4) Сторона покупателя
    if Runtime.requirePayment then
        setStatus("Жду оплату от " .. Runtime.buyer.Name, CONFIG.Colors.Warn)
        local paid = waitUntil(function()
            if not isTradeOpen() then return "closed" end
            if not buyerStillSeated() then return "left" end
            return theirOfferNonEmpty(readTradeState()) and "paid" or nil
        end, math.max(5, CONFIG.TradeTimeout - (os.clock() - tradeStart)), myRunId)
        if paid ~= "paid" then
            return abort("Оплата не поступила (" .. tostring(paid or "таймаут") .. ") — отмена", State.WAIT_BUYER)
        end
        log("Покупатель положил оплату: " .. table.concat(readTradeState().theirTexts, ", "), CONFIG.Colors.Good)
        sleep(1.5, myRunId) -- даём содержимому устояться
    else
        st = readTradeState()
        if theirOfferNonEmpty(st) then
            if CONFIG.AllowBuyerItems then
                log("Покупатель положил: " .. table.concat(st.theirTexts, ", "), CONFIG.Colors.SubText)
            else
                return abort("Покупатель положил что-то в окно (" .. table.concat(st.theirTexts, ", ") .. "), это запрещено — отмена", State.WAIT_BUYER)
            end
        end
    end
    if st.bottom ~= "" then log("Игра: " .. st.bottom, CONFIG.Colors.SubText) end

    -- 4.5) Ждём, пока разница ценности станет допустимой (обычно <= 40%)
    if CONFIG.WaitValueBalance then
        local lastShown = nil
        local balance = waitUntil(function()
            local cur = readTradeState()
            if not cur.open then return "closed" end
            if not buyerStillSeated() then return "left" end
            if verifyPartner(cur) == "mismatch" then return "mismatch" end
            if myOfferHasExtra(cur) then return "my_changed" end
            if not CONFIG.AllowBuyerItems and not Runtime.requirePayment and #cur.theirTexts > 0 then return "forbidden" end
            if cur.valueDiff == nil then return "unknown" end
            local shown = math.floor(cur.valueDiff + 0.5)
            if shown ~= lastShown then
                lastShown = shown
                setStatus(("Жду ценность: разница %d%% (нужно ≤ %d%%)"):format(shown, cur.valueMax), CONFIG.Colors.Warn)
            end
            if cur.valueDiff <= cur.valueMax then return "ok" end
            return nil
        end, CONFIG.ValueWaitTimeout, myRunId, 0.3)

        if balance == "closed" then return abort("Окно трейда закрылось, пока ждали ценность", State.WAIT_BUYER) end
        if balance == "left" then return abort("Покупатель ушёл со стола", State.WAIT_BUYER) end
        if balance == "mismatch" then return abort("Собеседник сменился — отмена") end
        if balance == "my_changed" then return abort("В моём окне лишний предмет — отмена", State.ERROR) end
        if balance == "forbidden" then return abort("Покупатель положил предметы, а это запрещено — отмена", State.WAIT_BUYER) end
        if balance == "unknown" then
            log("Не удалось прочитать разницу ценности, продолжаю без ожидания", CONFIG.Colors.Warn)
        elseif balance ~= "ok" then
            return abort("Покупатель не добрал ценность за " .. CONFIG.ValueWaitTimeout .. " c — отмена", State.WAIT_BUYER)
        else
            log("Разница ценности в норме", CONFIG.Colors.Good)
            sleep(1, myRunId) -- даём окну устояться после последнего изменения
            tradeStart = os.clock() -- таймаут подтверждения считаем заново
        end
    end

    -- 5) Финальная проверка перед подтверждением
    st = readTradeState()
    if CONFIG.WaitValueBalance and st.valueDiff and st.valueDiff > st.valueMax then
        return abort("Разница ценности снова выше нормы перед Accept — отмена", State.WAIT_BUYER)
    end
    if not st.open then return abort("Окно трейда закрылось до подтверждения", State.WAIT_BUYER) end
    pv = verifyPartner(st)
    if pv == "mismatch" or (pv == "unknown" and CONFIG.StrictPartnerCheck) then
        return abort("Финальная проверка собеседника не пройдена — отмена")
    end
    if not buyerStillSeated() then return abort("Покупатель ушёл со стола", State.WAIT_BUYER) end
    if CONFIG.StrictItemCheck and not myOfferHasFruit(st) then
        return abort("Фрукт пропал из окна — отмена", State.ERROR)
    end
    local snapshotTheir = table.concat(st.theirTexts, "|")

    setStatus("Подтверждаю трейд", CONFIG.Colors.Accent)
    TradeAPI.accept()
    log("Моя сторона подтверждена, жду покупателя")
    local bothReadySeen = false

    -- 6) Ждём завершения, продолжая проверять окно
    local result = waitUntil(function()
        local cur = readTradeState()
        if not cur.open then
            return "closed"
        end
        local v = verifyPartner(cur)
        if v == "mismatch" then return "mismatch" end
        if not buyerStillSeated() then return "left" end
        if cur.readyCount >= 2 then bothReadySeen = true end
        if table.concat(cur.theirTexts, "|") ~= snapshotTheir then
            -- покупатель поменял содержимое после моего подтверждения
            if Runtime.requirePayment and #cur.theirTexts < #st.theirTexts then
                return "changed"
            end
            if not CONFIG.AllowBuyerItems and not Runtime.requirePayment and #cur.theirTexts > 0 then
                return "changed"
            end
        end
        local extraNow = myOfferHasExtra(cur)
        if extraNow then return "my_changed" end
        if CONFIG.StrictItemCheck and not myOfferHasFruit(cur) then return "fruit_gone" end
        return nil
    end, math.max(5, CONFIG.TradeTimeout - (os.clock() - tradeStart)), myRunId)

    if result == "mismatch" then return abort("Собеседник сменился — отмена") end
    if result == "left" then return abort("Покупатель ушёл со стола — отмена", State.WAIT_BUYER) end
    if result == "changed" then return abort("Покупатель изменил своё окно после подтверждения — отмена", State.WAIT_BUYER) end
    if result == "my_changed" then return abort("В моём окне появился лишний предмет — отмена", State.ERROR) end
    if result == "fruit_gone" then return abort("Фрукт пропал из окна — отмена", State.ERROR) end
    if result ~= "closed" then return abort("Таймаут трейда — отмена", State.WAIT_BUYER) end

    -- 7) Окно закрылось: проверяем, что фрукт действительно ушёл
    local gone = waitUntil(function()
        return Runtime.fruitCountBefore > 0 and getFruitCount(Runtime.fruit) < Runtime.fruitCountBefore
    end, 6, myRunId, 1)
    if not gone then
        if bothReadySeen then
            -- инвентарь из GUI мог не обновиться; обе стороны были готовы — считаем выданным
            log("Обе стороны были готовы, окно закрылось — считаю трейд завершённым", CONFIG.Colors.Warn)
            return State.DONE
        end
        log("Окно закрылось, но фрукт остался (трейд отменён покупателем?)", CONFIG.Colors.Warn)
        return State.WAIT_BUYER
    end
    return State.DONE
end

Handlers[State.DONE] = function(myRunId)
    Runtime.lastResult = "done"
    setStatus("Готово! " .. Runtime.fruit .. " выдан " .. Runtime.buyer.Name, CONFIG.Colors.Good)
    log("ВЫДАНО: " .. Runtime.fruit .. " → " .. Runtime.buyer.Name .. " (" .. Runtime.buyer.DisplayName .. ")", CONFIG.Colors.Good)
    standUp()
    return nil -- конец цикла → IDLE
end

Handlers[State.ERROR] = function(myRunId)
    Runtime.lastResult = "error"
    setStatus("Ошибка: " .. tostring(Runtime.lastError or "см. лог"), CONFIG.Colors.Bad)
    standUp()
    return nil
end

-- Главный цикл
local function runMachine(myRunId)
    Runtime.attempts = 0
    setState(State.GOTO_TABLE)

    while Runtime.running and myRunId == Runtime.runId do
        local handler = Handlers[Runtime.state]
        if not handler then break end

        local ok, nextState = pcall(handler, myRunId)

        if ok then
            if nextState == nil then
                break
            end
            if nextState == State.ERROR and Runtime.lastError == nil then
                Runtime.lastError = "проверка безопасности не пройдена"
            end
            setState(nextState)
        else
            local err = nextState
            if err == STOP_SIGNAL then
                break
            elseif type(err) == "table" and err.tag == "FATAL" then
                Runtime.lastError = err.msg
                logError(err.msg)
                setState(State.ERROR)
            else
                -- RETRY или неожиданная ошибка Lua
                local msg = (type(err) == "table" and err.msg) or tostring(err)
                Runtime.attempts += 1
                logError(msg .. " (попытка " .. Runtime.attempts .. "/" .. CONFIG.MaxRetries .. ")")
                pcall(function() if isTradeOpen() then TradeAPI.cancel() end end)
                if Runtime.attempts >= CONFIG.MaxRetries then
                    Runtime.lastError = "превышено число попыток: " .. msg
                    setState(State.ERROR)
                else
                    setNoclip(false)
                    -- ждём респавна и возвращаемся к поиску стола
                    pcall(waitForCharacter, myRunId, 30)
                    setState(State.GOTO_TABLE)
                end
            end
        end
        task.wait()
    end

    -- Финализация
    setNoclip(false)
    if myRunId == Runtime.runId then
        Runtime.running = false
        if Runtime.state ~= State.ERROR and Runtime.state ~= State.DONE then
            setStatus("Остановлено", CONFIG.Colors.SubText)
        end
        setState(State.IDLE)
        if UI.StartBtn then pcall(function() UI.StartBtn.AutoButtonColor = true UI.StartBtn.BackgroundTransparency = 0 end) end
    end
end

----------------------------------------------------------------
-- 16. СТАРТ / СТОП
----------------------------------------------------------------
local function startWork()
    if Runtime.running then
        setStatus("Уже работает", CONFIG.Colors.Warn)
        return
    end
    if ServerMode.enabled then
        setStatus("Включена автовыдача с сервера: выключи её для ручной выдачи", CONFIG.Colors.Warn)
        return
    end

    -- a. Проверки
    local typed = UI.SelectedLabel and UI.SelectedLabel.Text or ""
    typed = typed:gsub("^%s+", ""):gsub("%s+$", "")
    if typed ~= "" then
        -- "Tiger" -> "Tiger-Tiger"
        selectedFruit = typed:find("-", 1, true) and typed or (typed:sub(1, 1):upper() .. typed:sub(2) .. "-" .. typed:sub(1, 1):upper() .. typed:sub(2))
    end
    if not selectedFruit then
        setStatus("Выберите фрукт из списка или впишите название", CONFIG.Colors.Bad)
        return
    end
    if getFruitCount(selectedFruit) <= 0 then
        log("Фрукт " .. selectedFruit .. " не найден в прочитанном инвентаре, наличие проверю в окне трейда", CONFIG.Colors.Warn)
    end
    local buyer, err = findPlayerByName(UI.BuyerBox and UI.BuyerBox.Text or "")
    if not buyer then
        setStatus(err, CONFIG.Colors.Bad)
        log(err, CONFIG.Colors.Bad)
        return
    end
    local waitSec = tonumber(UI.WaitBox and UI.WaitBox.Text or "")
    if not waitSec or waitSec < CONFIG.MinWaitPerTable then
        setStatus("Время ожидания: число от " .. CONFIG.MinWaitPerTable .. " секунд", CONFIG.Colors.Bad)
        return
    end
    if #getTradeTables() == 0 then
        setStatus("Торговые столы не найдены (см. CONFIG.Tables)", CONFIG.Colors.Bad)
        return
    end

    Runtime.fruit = selectedFruit
    Runtime.buyer = buyer
    Runtime.waitPerTable = waitSec
    Runtime.visited = {}
    Runtime.currentTable = nil
    Runtime.mySeat = nil
    Runtime.lastError = nil
    Runtime.stopRequested = false
    Runtime.running = true
    Runtime.runId += 1
    local myRunId = Runtime.runId

    log(("Старт: %s → %s (@%s), ожидание %d c, оплата: %s"):format(
        Runtime.fruit, buyer.DisplayName, buyer.Name, waitSec, Runtime.requirePayment and "да" or "нет"), CONFIG.Colors.Accent)
    if UI.BuyerBox then UI.BuyerBox.Text = buyer.Name end

    task.spawn(function()
        local ok, e = pcall(runMachine, myRunId)
        if not ok and e ~= STOP_SIGNAL then
            logError("Сбой главного цикла: " .. tostring(e))
            Runtime.running = false
            setState(State.IDLE)
        end
    end)
end

local function stopWork(silent)
    local wasRunning = Runtime.running
    Runtime.stopRequested = true
    Runtime.running = false
    Runtime.runId += 1
    setNoclip(false)
    pcall(function()
        if isTradeOpen() then
            TradeAPI.cancel()
            log("Трейд отменён по Стоп", CONFIG.Colors.Warn)
        end
    end)
    standUp()
    Runtime.currentTable = nil
    Runtime.mySeat = nil
    Runtime.visited = {}
    setState(State.IDLE)
    if not silent then
        setStatus("Остановлено", CONFIG.Colors.SubText)
        if wasRunning then log("Остановлено пользователем", CONFIG.Colors.Warn) end
    end
end


----------------------------------------------------------------
-- 16.4 АВТОВЫДАЧА С СЕРВЕРА
--   Скрипт раз в несколько секунд спрашивает сервер (панель на ПК),
--   есть ли заказ для этого аккаунта. Сервер отдаёт фрукт и ник
--   покупателя, скрипт ждёт покупателя на сервере Roblox, выдаёт
--   фрукт через стол и сообщает результат. Все запросы — обычный GET,
--   поэтому работает и через request(), и через game:HttpGet.
----------------------------------------------------------------
local HttpService = game:GetService("HttpService")

local function urlEncode(str)
    return (tostring(str):gsub("[^%w%-_%.~]", function(c) return string.format("%%%02X", string.byte(c)) end))
end

local function getRequestFn()
    local candidates = {
        rawget(genv, "request"), rawget(genv, "http_request"),
        (type(syn) == "table" and syn.request) or nil,
        (type(http) == "table" and http.request) or nil,
        (type(fluxus) == "table" and fluxus.request) or nil,
    }
    if type(request) == "function" then table.insert(candidates, 1, request) end
    if type(http_request) == "function" then table.insert(candidates, 2, http_request) end
    for _, fn in ipairs(candidates) do
        if type(fn) == "function" then return fn end
    end
    return nil
end

-- GET-запрос к серверу автовыдачи. Возвращает таблицу из JSON или nil, ошибка
local function serverGet(path, params)
    local base = tostring(CONFIG.Server.Url or ""):gsub("/+$", "")
    if base == "" then return nil, "не указан адрес сервера" end
    local q = {}
    for k, v in pairs(params or {}) do
        table.insert(q, urlEncode(k) .. "=" .. urlEncode(v))
    end
    local url = base .. path .. "?" .. table.concat(q, "&")

    local body, code
    local reqFn = getRequestFn()
    if reqFn then
        local ok, res = pcall(reqFn, { Url = url, Method = "GET" })
        if ok and type(res) == "table" then
            body, code = res.Body, tonumber(res.StatusCode)
        end
    end
    if body == nil then
        local ok, res = pcall(function() return game:HttpGet(url) end)
        if not ok then return nil, "сервер недоступен: " .. tostring(res) end
        body, code = res, 200
    end
    if code and code == 403 then return nil, "сервер отказал (403): проверь ключ в панели" end
    if code and (code < 200 or code >= 300) then return nil, "ответ сервера " .. tostring(code) end
    local okJ, data = pcall(function() return HttpService:JSONDecode(body) end)
    if not okJ or type(data) ~= "table" then return nil, "сервер вернул не JSON" end
    return data
end

local function serverReport(orderId, status, msg)
    for _ = 1, 3 do
        local data = serverGet("/agent/report", {
            key = CONFIG.Server.Key, order = orderId, status = status, msg = tostring(msg or ""):sub(1, 250),
        })
        if data then return data.ok end
        task.wait(2)
    end
    logError("Не удалось сообщить серверу результат заказа #" .. tostring(orderId))
    return false
end

local function saveServerSettings()
    if type(writefile) ~= "function" then return end
    pcall(writefile, CONFIG.Server.SaveFile, HttpService:JSONEncode({ url = CONFIG.Server.Url, key = CONFIG.Server.Key }))
end

local function loadServerSettings()
    if type(readfile) ~= "function" or type(isfile) ~= "function" then return end
    local ok, exists = pcall(isfile, CONFIG.Server.SaveFile)
    if not ok or not exists then return end
    local okR, raw = pcall(readfile, CONFIG.Server.SaveFile)
    if not okR then return end
    local okJ, data = pcall(function() return HttpService:JSONDecode(raw) end)
    if okJ and type(data) == "table" then
        if type(data.url) == "string" and data.url ~= "" then CONFIG.Server.Url = data.url end
        if type(data.key) == "string" then CONFIG.Server.Key = data.key end
    end
end

-- "Dragon" -> "Dragon-Dragon" (так фрукт называется в инвентаре)
local function toInternalFruit(name)
    name = tostring(name or "")
    if name:match("^(.+)%-%1$") then return name end
    return name .. "-" .. name
end

-- Только точное совпадение Username: выдаём строго тому, кто купил
local function findExactPlayer(nick)
    local q = tostring(nick or ""):lower()
    for _, p in ipairs(Players:GetPlayers()) do
        if p ~= LocalPlayer and p.Name:lower() == q then return p end
    end
    return nil
end

local function inventoryForServer()
    local ok, inv = pcall(getFruitInventory)
    if not ok or type(inv) ~= "table" then return nil end
    local okJ, json = pcall(function() return HttpService:JSONEncode(inv) end)
    return okJ and json or nil
end

local function serverStillMine(myLoop)
    return ServerMode.enabled and ServerMode.loopId == myLoop
end

local TeleportService = game:GetService("TeleportService")

-- После телепорта скрипт должен запуститься снова на новом сервере
local function queueSelfOnTeleport()
    if AUTO and AUTO.farm then return end -- автозапуск Saiko и так запустит скрипт
    local q = (type(queue_on_teleport) == "function" and queue_on_teleport)
        or (type(syn) == "table" and syn.queue_on_teleport) or nil
    if not q then return end
    local url = tostring(CONFIG.Server.Url):gsub("/+$", "")
    pcall(q, ("getgenv().AUTOGIVE = { url = %q, key = %q, anyPlace = true }\nloadstring(game:HttpGet(%q))()")
        :format(url, CONFIG.Server.Key, url .. "/script.lua"))
end

-- Режим «бот заходит к покупателю»: узнаём сервер покупателя и телепортируемся.
-- Возвращает "here" (мы уже на его сервере), "teleporting", "switched" (попросили покупателя зайти к нам) или nil (ещё ищем)
local lastTeleport = 0
local function goToBuyer(order, startedAt)
    local data = serverGet("/agent/target", { key = CONFIG.Server.Key, order = order.id })
    if not data then return nil end
    if data.state == "found" then
        if tostring(data.job) == tostring(game.JobId) then return "here" end
        if os.clock() - lastTeleport > 45 then
            lastTeleport = os.clock()
            log("Захожу на сервер покупателя " .. tostring(order.nick), CONFIG.Colors.Accent)
            queueSelfOnTeleport()
            local ok, e = pcall(function()
                TeleportService:TeleportToPlaceInstance(tonumber(data.place), tostring(data.job), LocalPlayer)
            end)
            if not ok then logError("Телепорт не удался: " .. tostring(e)) end
        end
        return "teleporting"
    end
    local hopeless = data.state == "no_cookie" or data.state == "error"
    if hopeless or os.clock() - startedAt > CONFIG.Server.SwitchAfter then
        local why = ({ hidden = "закрыты приглашения", not_in_game = "покупатель не в игре",
            no_cookie = "нет куки аккаунта", error = tostring(data.message or "ошибка") })[data.state] or tostring(data.state)
        serverGet("/agent/switch_to_bot", { key = CONFIG.Server.Key, order = order.id, reason = why })
        log("Не зашёл к покупателю (" .. why .. "), отправил ему ссылку на мой сервер", CONFIG.Colors.Warn)
        order.mode = "to_bot"
        return "switched"
    end
    return nil
end

-- Правило 40%: покупатель положил в трейд свои фрукты. Бот достаёт их из инвентаря по одному,
-- съедает и умирает (ресет), чтобы освободиться, и только потом берёт следующий фрукт.
local EAT_WORDS = { "eat", "yes", "confirm", "съесть", "да" }

local function waitAlive(timeout)
    local t0 = os.clock()
    while os.clock() - t0 < (timeout or 30) do
        if getCharacter() then return true end
        task.wait(0.5)
    end
    return false
end

local function findFruitTool(name)
    local key = tostring(name):lower():gsub("%-.*$", "")
    local function scan(parent)
        if not parent then return nil end
        for _, t in ipairs(parent:GetChildren()) do
            if t:IsA("Tool") and t.Name:lower():find(key, 1, true) and t.Name:lower():find("fruit", 1, true) then return t end
        end
        return nil
    end
    return scan(LocalPlayer:FindFirstChildOfClass("Backpack")) or scan(LocalPlayer.Character)
end

local function clickEatConfirm()
    local pg = LocalPlayer:FindFirstChildOfClass("PlayerGui")
    if not pg then return false end
    for _, b in ipairs(pg:GetDescendants()) do
        if (b:IsA("TextButton") or b:IsA("ImageButton")) and b.Visible then
            local txt = b:IsA("TextButton") and b.Text or ""
            if txt == "" then
                local l = b:FindFirstChildWhichIsA("TextLabel")
                txt = l and l.Text or ""
            end
            txt = txt:lower()
            for _, w in ipairs(EAT_WORDS) do
                if txt == w or txt:find("^" .. w .. "[%s!%.]") then
                    clickGuiButton(b)
                    return true
                end
            end
        end
    end
    return false
end

local function eatOneFruit(name)
    if not waitAlive(30) then return false, "персонаж не появился" end
    local tool = findFruitTool(name)
    if not tool then
        pcall(invokeComm, "LoadFruit", toInternalFruit(name))
        for _ = 1, 20 do
            tool = findFruitTool(name)
            if tool then break end
            task.wait(0.5)
        end
    end
    if not tool then return false, "не достал " .. tostring(name) .. " из инвентаря" end
    local _, hum = getCharacter()
    if not hum then return false, "персонаж умер" end
    pcall(function() hum:EquipTool(tool) end)
    task.wait(0.6)
    for _ = 1, 16 do
        pcall(function() tool:Activate() end)
        task.wait(0.5)
        clickEatConfirm()
        if tool.Parent == nil then break end
    end
    if tool.Parent ~= nil then return false, "не получилось съесть " .. tostring(name) end
    return true
end

local function eatReceivedFruits(list)
    for i, name in ipairs(list) do
        setStatus(("Съедаю фрукты покупателя: %s (%d/%d)"):format(tostring(name), i, #list), CONFIG.Colors.Accent)
        local ok, err = eatOneFruit(name)
        if ok then
            log("Съел " .. tostring(name), CONFIG.Colors.SubText)
        else
            logError("Правило 40%: " .. tostring(err))
        end
        -- умираем (ресет) и ждём возрождения, потом следующий фрукт
        pcall(function()
            local _, hum = getCharacter()
            if hum then hum.Health = 0 end
        end)
        task.wait(2)
        waitAlive(40)
        task.wait(1)
    end
end

local function runServerJob(order, myLoop)
    ServerMode.busy = true
    ServerMode.order = order
    ServerMode.cancelled = false
    local fruitInternal = toInternalFruit(order.fruit)
    log(("Заказ #%s: %s → %s"):format(tostring(order.id), tostring(order.fruit), tostring(order.nick)), CONFIG.Colors.Accent)

    -- 1. Ждём покупателя на нашем сервере Roblox (или сами идём к нему)
    local buyer
    local t0 = os.clock()
    local lastCheck = 0
    while serverStillMine(myLoop) and not ServerMode.cancelled do
        buyer = findExactPlayer(order.nick)
        if buyer then break end
        if order.mode == "to_buyer" and os.clock() - lastCheck > 8 then
            lastCheck = os.clock()
            local r = goToBuyer(order, t0)
            if r == "switched" then t0 = os.clock() end -- даём покупателю время зайти по ссылке
        end
        local left = CONFIG.Server.BuyerJoinTimeout - (os.clock() - t0)
        if left <= 0 then break end
        ServerMode.statusText = (order.mode == "to_buyer" and "иду к " or "жду ") .. tostring(order.nick)
        setStatus(("Заказ #%s: %s %s (%d c)"):format(tostring(order.id),
            order.mode == "to_buyer" and "иду на сервер" or "жду на сервере", tostring(order.nick), math.ceil(left)), CONFIG.Colors.Accent)
        task.wait(1)
    end

    if ServerMode.cancelled then
        log("Заказ #" .. tostring(order.id) .. " снят в панели", CONFIG.Colors.Warn)
    elseif not buyer then
        if serverStillMine(myLoop) then
            serverReport(order.id, "failed", "покупатель не зашёл на сервер за " .. math.floor(CONFIG.Server.BuyerJoinTimeout / 60) .. " мин")
        else
            serverReport(order.id, "failed", "автовыдача выключена на аккаунте")
        end
    else
        -- 2. Выдаём тем же циклом, что и в ручном режиме
        serverReport(order.id, "trading", buyer.Name)
        local waitSec = tonumber(UI.WaitBox and UI.WaitBox.Text or "") or CONFIG.WaitPerTable
        if waitSec < CONFIG.MinWaitPerTable then waitSec = CONFIG.MinWaitPerTable end
        Runtime.fruit = fruitInternal
        Runtime.buyer = buyer
        Runtime.waitPerTable = waitSec
        Runtime.visited = {}
        Runtime.currentTable = nil
        Runtime.mySeat = nil
        Runtime.lastError = nil
        Runtime.lastResult = nil
        Runtime.stopRequested = false
        Runtime.running = true
        Runtime.runId += 1
        local myRunId = Runtime.runId
        ServerMode.statusText = "выдаю " .. tostring(order.fruit) .. " → " .. buyer.Name
        if UI.BuyerBox then UI.BuyerBox.Text = buyer.Name end
        if UI.SelectedLabel then UI.SelectedLabel.Text = fruitInternal end
        log(("Покупатель %s на сервере, выдаю %s"):format(buyer.Name, fruitInternal), CONFIG.Colors.Good)

        task.delay(CONFIG.Server.JobTimeout, function()
            if Runtime.running and Runtime.runId == myRunId then
                Runtime.lastError = "не успели выдать за " .. math.floor(CONFIG.Server.JobTimeout / 60) .. " мин"
                logError(Runtime.lastError)
                stopWork(true)
            end
        end)

        local ok, e = pcall(runMachine, myRunId)
        if not ok and e ~= STOP_SIGNAL then
            Runtime.lastError = Runtime.lastError or tostring(e)
        end
        Runtime.running = false

        if ServerMode.cancelled then
            log("Заказ #" .. tostring(order.id) .. " снят в панели во время выдачи", CONFIG.Colors.Warn)
        elseif Runtime.lastResult == "done" then
            serverReport(order.id, "done", buyer.Name)
            if order.eat and type(order.offer) == "table" and #order.offer > 0 then
                standUp()
                ServerMode.statusText = "съедаю фрукты покупателя"
                local okE, errE = pcall(eatReceivedFruits, order.offer)
                if not okE then logError("Правило 40%: " .. tostring(errE)) end
            end
        else
            local reason = Runtime.lastError
            if not reason and buyer.Parent ~= Players then reason = "покупатель вышел с сервера" end
            if not reason and not serverStillMine(myLoop) then reason = "остановлено вручную" end
            serverReport(order.id, "failed", reason or "выдача прервана")
        end
        standUp()
    end

    ServerMode.busy = false
    ServerMode.order = nil
    ServerMode.statusText = ""
    ServerMode.lastInv = 0 -- после выдачи сразу отправим свежий инвентарь
end

local function serverLoop(myLoop)
    local lastErr = nil
    while serverStillMine(myLoop) do
        local idle = not ServerMode.busy and not Runtime.running
        local params = {
            key = CONFIG.Server.Key,
            want = idle and 1 or 0,
            user = LocalPlayer.Name,
            place = tostring(game.PlaceId),
            server = tostring(game.JobId),
            status = idle and "свободен" or (ServerMode.statusText ~= "" and ServerMode.statusText or "занят"),
            wait = math.floor(CONFIG.Server.BuyerJoinTimeout / 60),
        }
        if idle and os.clock() - ServerMode.lastInv >= CONFIG.Server.InventoryEvery then
            local inv = inventoryForServer()
            if inv then
                params.fruits_json = inv
                ServerMode.lastInv = os.clock()
            end
        end

        local data, err = serverGet("/agent/poll", params)
        if not serverStillMine(myLoop) then break end
        if data and type(data.tables) == "table" then SavedTables.fromServer = data.tables end
        if not data then
            if err ~= lastErr then logError("Сервер автовыдачи: " .. tostring(err)) end
            lastErr = err
            if UI.ServerBtn then UI.ServerBtn.Text = "Автовыдача с сервера: нет связи" end
        else
            if lastErr ~= nil or (UI.ServerBtn and UI.ServerBtn.Text ~= "Автовыдача с сервера: ВКЛ") then
                log("Связь с сервером есть, аккаунт: " .. tostring(data.account), CONFIG.Colors.Good)
            end
            lastErr = nil
            if UI.ServerBtn then UI.ServerBtn.Text = "Автовыдача с сервера: ВКЛ" end
            if data.warn and data.warn ~= "" then
                logError(data.warn)
            end
            local order = data.order
            if type(order) == "table" and order.id then
                if idle then
                    task.spawn(function()
                        local ok, e = pcall(runServerJob, order, myLoop)
                        if not ok then
                            logError("Сбой выдачи заказа: " .. tostring(e))
                            ServerMode.busy = false
                            ServerMode.order = nil
                        end
                    end)
                end
            elseif ServerMode.busy and ServerMode.order then
                -- заказ сняли или вернули в очередь в панели
                ServerMode.cancelled = true
                if Runtime.running then stopWork(true) end
            elseif idle then
                setStatus("Автовыдача: жду заказы", CONFIG.Colors.SubText)
            end
        end
        task.wait(CONFIG.Server.PollInterval)
    end
end

local function setServerMode(on)
    if on then
        if Runtime.running then
            setStatus("Сначала останови ручную выдачу", CONFIG.Colors.Warn)
            return
        end
        CONFIG.Server.Url = (UI.ServerUrlBox and UI.ServerUrlBox.Text ~= "" and UI.ServerUrlBox.Text) or CONFIG.Server.Url
        CONFIG.Server.Key = (UI.ServerKeyBox and UI.ServerKeyBox.Text) or CONFIG.Server.Key
        CONFIG.Server.Url = CONFIG.Server.Url:gsub("^%s+", ""):gsub("%s+$", "")
        CONFIG.Server.Key = CONFIG.Server.Key:gsub("^%s+", ""):gsub("%s+$", "")
        if CONFIG.Server.Key == "" then
            setStatus("Вставь ключ аккаунта из панели", CONFIG.Colors.Bad)
            return
        end
        saveServerSettings()
        ServerMode.enabled = true
        ServerMode.loopId += 1
        ServerMode.lastInv = 0
        local myLoop = ServerMode.loopId
        log("Автовыдача с сервера включена: " .. CONFIG.Server.Url, CONFIG.Colors.Accent)
        if UI.ServerBtn then
            UI.ServerBtn.Text = "Автовыдача с сервера: подключаюсь…"
            UI.ServerBtn.TextColor3 = CONFIG.Colors.Good
        end
        task.spawn(function()
            local ok, e = pcall(serverLoop, myLoop)
            if not ok then logError("Автовыдача: " .. tostring(e)) end
        end)
    else
        local was = ServerMode.enabled
        ServerMode.enabled = false
        ServerMode.loopId += 1
        if UI.ServerBtn then
            UI.ServerBtn.Text = "Автовыдача с сервера: ВЫКЛ"
            UI.ServerBtn.TextColor3 = CONFIG.Colors.SubText
        end
        if was then log("Автовыдача с сервера выключена", CONFIG.Colors.Warn) end
    end
end

----------------------------------------------------------------
-- 16.5 ДИАГНОСТИКА (кнопка "Диагностика": копирует отчёт в буфер обмена)
----------------------------------------------------------------
local function dumpValue(v, depth, out, indent)
    indent = indent or ""
    if type(v) ~= "table" then
        table.insert(out, indent .. tostring(v))
        return
    end
    if depth <= 0 then table.insert(out, indent .. "{...}") return end
    for k, val in pairs(v) do
        if type(val) == "table" then
            table.insert(out, indent .. tostring(k) .. " = {")
            dumpValue(val, depth - 1, out, indent .. "  ")
            table.insert(out, indent .. "}")
        else
            table.insert(out, indent .. tostring(k) .. " = " .. tostring(val) .. " (" .. typeof(val) .. ")")
        end
    end
end

local function dumpGuiTree(root, depth, out, indent)
    indent = indent or ""
    if depth < 0 then return end
    for _, c in ipairs(root:GetChildren()) do
        local extra = ""
        if c:IsA("TextLabel") or c:IsA("TextButton") or c:IsA("TextBox") then
            extra = ' text="' .. tostring(c.Text):sub(1, 40) .. '"'
        end
        if c:IsA("GuiObject") then
            extra = extra .. (c.Visible and "" or " [hidden]")
        end
        table.insert(out, indent .. c.Name .. " <" .. c.ClassName .. ">" .. extra)
        dumpGuiTree(c, depth - 1, out, indent .. "  ")
    end
end

local function runDiagnostics()
    local out = { "=== AutoFruit diagnostics ===" }

    -- Инвентарь: сырые ответы всех команд
    local commands = { CONFIG.InventoryCommand }
    for _, c in ipairs(CONFIG.InventoryCommandsFallback or {}) do table.insert(commands, c) end
    for _, cmd in ipairs(commands) do
        local ok, inv = invokeComm(cmd)
        table.insert(out, "--- CommF_('" .. cmd .. "') ok=" .. tostring(ok) .. " type=" .. type(inv))
        if ok and type(inv) == "table" then
            local n = 0
            for k, item in pairs(inv) do
                n += 1
                if n <= 8 then
                    table.insert(out, "[" .. tostring(k) .. "]")
                    dumpValue(item, 2, out, "  ")
                end
            end
            table.insert(out, "всего элементов: " .. n)
        elseif not ok then
            table.insert(out, tostring(inv))
        end
    end
    table.insert(out, "--- метки 'Blox Fruit' в PlayerGui:")
    local pgd = LocalPlayer:FindFirstChild("PlayerGui")
    local cntBF = 0
    if pgd then
        for _, d in ipairs(pgd:GetDescendants()) do
            if d:IsA("TextLabel") and d.Text == "Blox Fruit" and cntBF < 25 then
                cntBF += 1
                local texts = {}
                for _, sib in ipairs(d.Parent:GetDescendants()) do
                    if sib:IsA("TextLabel") and sib ~= d and sib.Text ~= "" then table.insert(texts, sib.Text) end
                end
                table.insert(out, "  " .. d:GetFullName() .. " [" .. table.concat(texts, "|") .. "]" .. (isGuiVisible(d) and "" or " hidden"))
            end
        end
    end
    local parsed = getFruitInventory()
    table.insert(out, "--- распознано как фрукты:")
    for name, cnt in pairs(parsed) do table.insert(out, "  " .. name .. " x" .. cnt) end

    -- Remotes
    local folder = getRemotesFolder()
    table.insert(out, "--- ReplicatedStorage." .. CONFIG.RemotesFolder .. ":")
    if folder then
        for _, r in ipairs(folder:GetChildren()) do
            if r:IsA("RemoteFunction") or r:IsA("RemoteEvent") then
                table.insert(out, "  " .. r.Name .. " <" .. r.ClassName .. ">")
            end
        end
    end

    -- Окно трейда (открой трейд перед нажатием, чтобы увидеть структуру)
    local win = getTradeWindow()
    table.insert(out, "--- окно трейда: " .. (win and win:GetFullName() or "не найдено по CONFIG.TradeGui.WindowNames"))
    local pg = LocalPlayer:FindFirstChild("PlayerGui")
    if pg then
        for _, sg in ipairs(pg:GetChildren()) do
            for _, d in ipairs(sg:GetDescendants()) do
                if d:IsA("GuiObject") and d.Visible and d.Name:lower():find("trade") then
                    table.insert(out, "кандидат: " .. d:GetFullName())
                end
            end
        end
    end
    if win then
        dumpGuiTree(win, 5, out, "  ")
        local st = readTradeState()
        local names = {}
        for _, p in ipairs(st.partners) do table.insert(names, p.Name) end
        table.insert(out, "собеседник: " .. (#names > 0 and table.concat(names, ", ") or "НЕ прочитан"))
        table.insert(out, "моя сторона найдена=" .. tostring(st.mySideFound) .. ": " .. table.concat(st.myTexts, " | "))
        table.insert(out, "его сторона найдена=" .. tostring(st.theirSideFound) .. ": " .. table.concat(st.theirTexts, " | "))
    end

    -- Столы
    local okT, tables = pcall(getTradeTables)
    table.insert(out, "--- столов найдено: " .. (okT and #tables or ("ошибка " .. tostring(tables))))
    table.insert(out, "StreamingEnabled=" .. tostring(workspace.StreamingEnabled))
    local _, _, hrp = getCharacter()
    local seatsInfo = {}
    for _, d in ipairs(workspace:GetDescendants()) do
        if isSeat(d) then
            local dist = hrp and math.floor((d.Position - hrp.Position).Magnitude) or -1
            table.insert(seatsInfo, { dist = dist, text = d:GetFullName() .. " (" .. dist .. " studs)" })
        end
    end
    table.sort(seatsInfo, function(a, b) return a.dist < b.dist end)
    table.insert(out, "--- ближайшие сиденья (всего " .. #seatsInfo .. "):")
    for i = 1, math.min(30, #seatsInfo) do table.insert(out, "  " .. seatsInfo[i].text) end
    local prompts = 0
    for _, d in ipairs(workspace:GetDescendants()) do
        if d:IsA("ProximityPrompt") and prompts < 20 then
            prompts += 1
            table.insert(out, "  prompt: " .. d:GetFullName() .. ' "' .. d.ActionText .. '" / "' .. d.ObjectText .. '"')
        end
    end

    local text = table.concat(out, "\n")
    print(text)
    local copied = false
    if type(setclipboard) == "function" then
        copied = pcall(setclipboard, text)
    elseif type(toclipboard) == "function" then
        copied = pcall(toclipboard, text)
    end
    log("Диагностика: " .. (copied and "скопирована в буфер обмена" or "выведена в консоль (F9)"), CONFIG.Colors.Accent)
end

----------------------------------------------------------------
-- 17. GUI
----------------------------------------------------------------
local GUI_NAME = "AutoFruitGiverGui"

local function getGuiParent()
    if type(gethui) == "function" then
        local ok, h = pcall(gethui)
        if ok and h then return h end
    end
    local ok = pcall(function() return CoreGui.Name end)
    if ok then return CoreGui end
    return LocalPlayer:WaitForChild("PlayerGui")
end

-- Удаляем старые копии GUI во всех возможных местах
local function removeOldGuis()
    local parents = { CoreGui, LocalPlayer:FindFirstChild("PlayerGui") }
    if type(gethui) == "function" then
        local ok, h = pcall(gethui)
        if ok and h then table.insert(parents, h) end
    end
    for _, p in ipairs(parents) do
        pcall(function()
            local old = p:FindFirstChild(GUI_NAME)
            while old do
                old:Destroy()
                old = p:FindFirstChild(GUI_NAME)
            end
        end)
    end
end

local function corner(parent, r)
    local c = Instance.new("UICorner")
    c.CornerRadius = UDim.new(0, r or 6)
    c.Parent = parent
    return c
end

local function make(className, props, parent)
    local inst = Instance.new(className)
    for k, v in pairs(props) do inst[k] = v end
    inst.Parent = parent
    return inst
end

local function makeLabel(text, parent, order, size)
    return make("TextLabel", {
        BackgroundTransparency = 1,
        Size = UDim2.new(1, 0, 0, size or 18),
        Font = Enum.Font.GothamBold,
        TextSize = 13,
        TextXAlignment = Enum.TextXAlignment.Left,
        TextColor3 = CONFIG.Colors.SubText,
        Text = text,
        LayoutOrder = order,
    }, parent)
end

local function makeButton(text, parent, color, order, size)
    local b = make("TextButton", {
        BackgroundColor3 = color or CONFIG.Colors.Panel,
        Size = size or UDim2.new(1, 0, 0, 30),
        Font = Enum.Font.GothamBold,
        TextSize = 14,
        TextColor3 = CONFIG.Colors.Text,
        Text = text,
        AutoButtonColor = true,
        LayoutOrder = order or 0,
    }, parent)
    corner(b, 6)
    return b
end

local function makeBox(placeholder, parent, order, default)
    local b = make("TextBox", {
        BackgroundColor3 = CONFIG.Colors.Input,
        Size = UDim2.new(1, 0, 0, 30),
        Font = Enum.Font.Gotham,
        TextSize = 14,
        TextColor3 = CONFIG.Colors.Text,
        PlaceholderText = placeholder,
        PlaceholderColor3 = CONFIG.Colors.SubText,
        Text = default or "",
        ClearTextOnFocus = false,
        TextXAlignment = Enum.TextXAlignment.Left,
        LayoutOrder = order,
    }, parent)
    corner(b, 6)
    make("UIPadding", { PaddingLeft = UDim.new(0, 8), PaddingRight = UDim.new(0, 8) }, b)
    return b
end

local function rebuildFruitList()
    if not UI.FruitList then return end
    for _, c in ipairs(UI.FruitList:GetChildren()) do
        if c:IsA("TextButton") or (c:IsA("TextLabel") and c.Name == "Empty") then c:Destroy() end
    end

    local ok, inv = pcall(getFruitInventory)
    if not ok then
        logError("Чтение инвентаря: " .. tostring(inv))
        inv = {}
    end

    local names = {}
    for name in pairs(inv) do table.insert(names, name) end
    table.sort(names)

    if #names == 0 then
        make("TextLabel", {
            Name = "Empty",
            BackgroundTransparency = 1,
            Size = UDim2.new(1, -6, 0, 26),
            Font = Enum.Font.Gotham,
            TextSize = 13,
            TextColor3 = CONFIG.Colors.SubText,
            Text = "Фрукты не найдены",
        }, UI.FruitList)
        selectedFruit = nil
        log("Инвентарь: фруктов нет", CONFIG.Colors.Warn)
        return
    end

    if selectedFruit and not inv[selectedFruit] then selectedFruit = nil end

    for i, name in ipairs(names) do
        local btn = makeButton(("%s  x%d"):format(name, inv[name]), UI.FruitList, CONFIG.Colors.Input, i, UDim2.new(1, -6, 0, 26))
        btn.TextXAlignment = Enum.TextXAlignment.Left
        btn.Font = Enum.Font.Gotham
        btn.TextSize = 13
        make("UIPadding", { PaddingLeft = UDim.new(0, 8) }, btn)
        if name == selectedFruit then btn.BackgroundColor3 = CONFIG.Colors.Selected end
        btn.MouseButton1Click:Connect(function()
            if Runtime.running then
                setStatus("Нельзя менять фрукт во время работы", CONFIG.Colors.Warn)
                return
            end
            selectedFruit = name
            for _, other in ipairs(UI.FruitList:GetChildren()) do
                if other:IsA("TextButton") then other.BackgroundColor3 = CONFIG.Colors.Input end
            end
            btn.BackgroundColor3 = CONFIG.Colors.Selected
            UI.SelectedLabel.Text = fruitDisplayName(name)
        end)
    end
    UI.SelectedLabel.Text = selectedFruit and fruitDisplayName(selectedFruit) or ""
    log("Инвентарь обновлён: " .. #names .. " фрукт(ов)")
end

local function buildGui()
    removeOldGuis()
    local C = CONFIG.Colors

    local gui = Instance.new("ScreenGui")
    gui.Name = GUI_NAME
    gui.ResetOnSpawn = false
    gui.ZIndexBehavior = Enum.ZIndexBehavior.Sibling
    gui.DisplayOrder = 999
    if syn and type(syn.protect_gui) == "function" then
        pcall(syn.protect_gui, gui)
    end
    gui.Parent = getGuiParent()
    UI.Gui = gui

    local main = make("Frame", {
        Name = "Main",
        BackgroundColor3 = C.Background,
        BorderSizePixel = 0,
        Position = UDim2.new(0, 60, 0, 80),
        Size = UDim2.new(0, 340, 0, 620),
        Active = true,
    }, gui)
    corner(main, 10)
    make("UIStroke", { Color = C.Accent, Thickness = 1, Transparency = 0.5 }, main)
    UI.Main = main

    -- Заголовок (за него таскаем)
    local title = make("Frame", {
        Name = "TitleBar",
        BackgroundColor3 = C.TitleBar,
        BorderSizePixel = 0,
        Size = UDim2.new(1, 0, 0, 34),
        Active = true,
    }, main)
    corner(title, 10)
    make("TextLabel", {
        BackgroundTransparency = 1,
        Position = UDim2.new(0, 12, 0, 0),
        Size = UDim2.new(1, -120, 1, 0),
        Font = Enum.Font.GothamBold,
        TextSize = 14,
        TextColor3 = C.Text,
        TextXAlignment = Enum.TextXAlignment.Left,
        Text = "Автовыдача фрукта",
    }, title)
    UI.StateLabel = make("TextLabel", {
        BackgroundTransparency = 1,
        Position = UDim2.new(1, -150, 0, 0),
        Size = UDim2.new(0, 90, 1, 0),
        Font = Enum.Font.Code,
        TextSize = 12,
        TextColor3 = C.Accent,
        TextXAlignment = Enum.TextXAlignment.Right,
        Text = State.IDLE,
    }, title)
    local minBtn = makeButton("–", title, C.Panel, 0, UDim2.new(0, 26, 0, 22))
    minBtn.Position = UDim2.new(1, -60, 0, 6)
    local closeBtn = makeButton("×", title, C.Bad, 0, UDim2.new(0, 26, 0, 22))
    closeBtn.Position = UDim2.new(1, -30, 0, 6)

    -- Контент
    local content = make("ScrollingFrame", {
        Name = "Content",
        BackgroundTransparency = 1,
        BorderSizePixel = 0,
        Position = UDim2.new(0, 12, 0, 42),
        Size = UDim2.new(1, -24, 1, -50),
        CanvasSize = UDim2.new(0, 0, 0, 0),
        AutomaticCanvasSize = Enum.AutomaticSize.Y,
        ScrollBarThickness = 4,
        ScrollBarImageColor3 = C.Accent,
    }, main)
    make("UIListLayout", { Padding = UDim.new(0, 6), SortOrder = Enum.SortOrder.LayoutOrder }, content)
    UI.Content = content

    -- Блок автовыдачи с сервера (сверху окна)
    loadServerSettings()
    makeLabel("Автовыдача с сервера: адрес и ключ аккаунта из панели", content, -4)
    UI.ServerUrlBox = makeBox("http://127.0.0.1:8000", content, -3, CONFIG.Server.Url)
    UI.ServerKeyBox = makeBox("ключ аккаунта (панель → Аккаунты → Ключ)", content, -2, CONFIG.Server.Key)
    local serverBtn = makeButton("Автовыдача с сервера: ВЫКЛ", content, C.Panel, -1)
    serverBtn.TextSize = 13
    serverBtn.TextColor3 = C.SubText
    UI.ServerBtn = serverBtn
    serverBtn.MouseButton1Click:Connect(function()
        local ok, e = pcall(setServerMode, not ServerMode.enabled)
        if not ok then logError("Автовыдача: " .. tostring(e)) end
    end)

    makeLabel("Фрукт из инвентаря", content, 1)
    local fruitList = make("ScrollingFrame", {
        BackgroundColor3 = C.Panel,
        BorderSizePixel = 0,
        Size = UDim2.new(1, 0, 0, 120),
        CanvasSize = UDim2.new(0, 0, 0, 0),
        AutomaticCanvasSize = Enum.AutomaticSize.Y,
        ScrollBarThickness = 4,
        ScrollBarImageColor3 = C.Accent,
        LayoutOrder = 2,
    }, content)
    corner(fruitList, 6)
    make("UIListLayout", { Padding = UDim.new(0, 3), SortOrder = Enum.SortOrder.LayoutOrder }, fruitList)
    make("UIPadding", { PaddingTop = UDim.new(0, 3), PaddingLeft = UDim.new(0, 3) }, fruitList)
    UI.FruitList = fruitList

    -- Выбранный фрукт: заполняется кликом по списку или вписывается вручную (например "Tiger")
    UI.SelectedLabel = makeBox("Фрукт: выбери в списке или впиши (напр. Tiger)", content, 3)

    local toolsRow = make("Frame", { BackgroundTransparency = 1, Size = UDim2.new(1, 0, 0, 30), LayoutOrder = 4 }, content)
    local refreshBtn = makeButton("Обновить инвентарь", toolsRow, C.Panel, 0, UDim2.new(0.4, -4, 1, 0))
    refreshBtn.TextSize = 13
    local diagBtn = makeButton("Диагностика", toolsRow, C.Panel, 0, UDim2.new(0.3, -4, 1, 0))
    diagBtn.Position = UDim2.new(0.4, 2, 0, 0)
    diagBtn.TextSize = 13
    local tableBtn = makeButton("Запомнить стол", toolsRow, C.Panel, 0, UDim2.new(0.3, -2, 1, 0))
    tableBtn.Position = UDim2.new(0.7, 2, 0, 0)
    tableBtn.TextSize = 13
    tableBtn.MouseButton1Click:Connect(function()
        local _, _, hrp = getCharacter()
        if not hrp then return logError("Нет персонажа: встань у стола и нажми ещё раз") end
        local pos = hrp.Position
        SavedTables.remember(pos)
        log(("Стол запомнен для этого моря: %.0f, %.0f, %.0f"):format(pos.X, pos.Y, pos.Z), CONFIG.Colors.Good)
        if CONFIG.Server.Key ~= "" then
            task.spawn(function()
                local d = serverGet("/agent/save_table", { key = CONFIG.Server.Key, place = tostring(game.PlaceId),
                    x = ("%.1f"):format(pos.X), y = ("%.1f"):format(pos.Y), z = ("%.1f"):format(pos.Z) })
                if d and d.ok then log("Стол сохранён на сервере: его увидят все аккаунты", CONFIG.Colors.Good) end
            end)
        end
    end)
    diagBtn.MouseButton1Click:Connect(function()
        task.spawn(function()
            local ok, e = pcall(runDiagnostics)
            if not ok then logError("Диагностика: " .. tostring(e)) end
        end)
    end)

    makeLabel("Ник покупателя (Username или DisplayName)", content, 5)
    UI.BuyerBox = makeBox("например: Player123", content, 6)

    makeLabel("Время ожидания на одном столе, сек (мин. " .. CONFIG.MinWaitPerTable .. ")", content, 7)
    UI.WaitBox = makeBox(tostring(CONFIG.MinWaitPerTable), content, 8, tostring(CONFIG.WaitPerTable))

    -- Переключатель оплаты
    local payBtn = makeButton("", content, C.Panel, 9)
    local function updatePay()
        payBtn.Text = "Требовать оплату в окне трейда: " .. (Runtime.requirePayment and "ВКЛ" or "ВЫКЛ")
        payBtn.TextColor3 = Runtime.requirePayment and C.Good or C.SubText
    end
    updatePay()
    payBtn.TextSize = 13

    -- Старт/Стоп в одной строке
    local row = make("Frame", { BackgroundTransparency = 1, Size = UDim2.new(1, 0, 0, 34), LayoutOrder = 10 }, content)
    local startBtn = makeButton("Старт", row, C.Good, 0, UDim2.new(0.5, -3, 1, 0))
    local stopBtn = makeButton("Стоп", row, C.Bad, 0, UDim2.new(0.5, -3, 1, 0))
    stopBtn.Position = UDim2.new(0.5, 3, 0, 0)
    UI.StartBtn = startBtn

    UI.Status = make("TextLabel", {
        BackgroundColor3 = C.Panel,
        Size = UDim2.new(1, 0, 0, 0),
        AutomaticSize = Enum.AutomaticSize.Y,
        Font = Enum.Font.GothamBold,
        TextSize = 13,
        TextWrapped = true,
        TextXAlignment = Enum.TextXAlignment.Left,
        TextColor3 = C.Text,
        Text = "Статус: ожидание",
        LayoutOrder = 11,
    }, content)
    corner(UI.Status, 6)
    make("UIPadding", { PaddingLeft = UDim.new(0, 8), PaddingRight = UDim.new(0, 8), PaddingTop = UDim.new(0, 6), PaddingBottom = UDim.new(0, 6) }, UI.Status)

    makeLabel("Лог", content, 12)
    local logList = make("ScrollingFrame", {
        BackgroundColor3 = C.Panel,
        BorderSizePixel = 0,
        Size = UDim2.new(1, 0, 0, 140),
        CanvasSize = UDim2.new(0, 0, 0, 0),
        AutomaticCanvasSize = Enum.AutomaticSize.Y,
        ScrollBarThickness = 4,
        ScrollBarImageColor3 = C.Accent,
        LayoutOrder = 13,
    }, content)
    corner(logList, 6)
    make("UIListLayout", { Padding = UDim.new(0, 2), SortOrder = Enum.SortOrder.LayoutOrder }, logList)
    make("UIPadding", { PaddingTop = UDim.new(0, 4), PaddingLeft = UDim.new(0, 6) }, logList)
    UI.LogList = logList

    -- Обработчики кнопок (каждый в pcall, чтобы GUI не падал)
    refreshBtn.MouseButton1Click:Connect(function()
        local ok, e = pcall(rebuildFruitList)
        if not ok then logError(e) end
    end)
    payBtn.MouseButton1Click:Connect(function()
        if Runtime.running then
            setStatus("Нельзя менять во время работы", CONFIG.Colors.Warn)
            return
        end
        Runtime.requirePayment = not Runtime.requirePayment
        updatePay()
    end)
    startBtn.MouseButton1Click:Connect(function()
        local ok, e = pcall(startWork)
        if not ok then logError("Старт: " .. tostring(e)) end
    end)
    stopBtn.MouseButton1Click:Connect(function()
        pcall(setServerMode, false)
        local ok, e = pcall(stopWork)
        if not ok then logError("Стоп: " .. tostring(e)) end
    end)

    -- Сворачивание
    local minimized = false
    minBtn.MouseButton1Click:Connect(function()
        minimized = not minimized
        content.Visible = not minimized
        main.Size = minimized and UDim2.new(0, 340, 0, 34) or UDim2.new(0, 340, 0, 620)
        minBtn.Text = minimized and "+" or "–"
    end)
    closeBtn.MouseButton1Click:Connect(function()
        if genv[GLOBAL_KEY] then pcall(genv[GLOBAL_KEY].destroy) end
    end)

    -- Перетаскивание мышью / пальцем
    local dragging, dragStart, startPos = false, nil, nil
    title.InputBegan:Connect(function(input)
        if input.UserInputType == Enum.UserInputType.MouseButton1 or input.UserInputType == Enum.UserInputType.Touch then
            dragging = true
            dragStart = input.Position
            startPos = main.Position
            input.Changed:Connect(function()
                if input.UserInputState == Enum.UserInputState.End then dragging = false end
            end)
        end
    end)
    table.insert(Connections, UserInputService.InputChanged:Connect(function(input)
        if dragging and (input.UserInputType == Enum.UserInputType.MouseMovement or input.UserInputType == Enum.UserInputType.Touch) then
            local d = input.Position - dragStart
            main.Position = UDim2.new(startPos.X.Scale, startPos.X.Offset + d.X, startPos.Y.Scale, startPos.Y.Offset + d.Y)
        end
    end))
end

----------------------------------------------------------------
-- 18. ЗАПУСК
----------------------------------------------------------------
local function destroy()
    pcall(setServerMode, false)
    pcall(stopWork, true)
    for _, c in ipairs(Connections) do pcall(function() c:Disconnect() end) end
    Connections = {}
    setNoclip(false)
    pcall(function() if UI.Gui then UI.Gui:Destroy() end end)
    removeOldGuis()
    if genv[GLOBAL_KEY] and genv[GLOBAL_KEY].destroy == destroy then
        genv[GLOBAL_KEY] = nil
    end
end

genv[GLOBAL_KEY] = { destroy = destroy, runtime = Runtime, config = CONFIG, TradeAPI = TradeAPI, getTradeTables = getTradeTables }

local okGui, errGui = pcall(buildGui)
if not okGui then
    warn("[AutoFruit] Не удалось создать GUI: " .. tostring(errGui))
    return
end

log("Скрипт загружен. Remotes: " .. (getRemotesFolder() and "найдены" or "НЕ найдены"),
    getRemotesFolder() and CONFIG.Colors.Good or CONFIG.Colors.Bad)
task.spawn(function()
    local ok, e = pcall(rebuildFruitList)
    if not ok then logError(e) end
    local okT, tables = pcall(getTradeTables)
    if okT then
        log("Найдено торговых столов: " .. #tables, #tables > 0 and CONFIG.Colors.Good or CONFIG.Colors.Warn)
    end
end)


-- Автозапуск из Saiko (или повторный запуск после телепорта): выбрать команду, узнать ключ и включить автовыдачу
if AUTO and (AUTO.farm or AUTO.key) then
    task.spawn(function()
        if not game:IsLoaded() then game.Loaded:Wait() end
        CONFIG.Server.Url = tostring(AUTO.url or CONFIG.Server.Url)
        if UI.ServerUrlBox then UI.ServerUrlBox.Text = CONFIG.Server.Url end

        -- Blox Fruits при входе просит выбрать команду
        for _ = 1, 20 do
            if LocalPlayer.Team ~= nil and LocalPlayer.Character then break end
            pcall(invokeComm, "SetTeam", CONFIG.Server.Team)
            task.wait(3)
        end
        pcall(waitForCharacter, Runtime.runId, 60)
        task.wait(5)

        if AUTO.key then
            CONFIG.Server.Key = tostring(AUTO.key)
            if UI.ServerKeyBox then UI.ServerKeyBox.Text = CONFIG.Server.Key end
            pcall(setServerMode, true)
        end
        while AUTO.farm and not ServerMode.enabled do
            local data, err = serverGet("/agent/whoami", { farm = AUTO.farm, user = LocalPlayer.Name })
            if data and data.key then
                CONFIG.Server.Key = data.key
                if UI.ServerKeyBox then UI.ServerKeyBox.Text = data.key end
                log("Автозапуск: аккаунт " .. tostring(data.account) .. " подключён к серверу", CONFIG.Colors.Good)
                pcall(setServerMode, true)
                break
            end
            logError("Автозапуск: " .. tostring(err) .. ", повтор через 15 c")
            task.wait(15)
        end
    end)
end

-- Если покупатель вышел во время работы — немедленно останавливаемся
table.insert(Connections, Players.PlayerRemoving:Connect(function(p)
    if Runtime.running and p == Runtime.buyer then
        log("Покупатель " .. p.Name .. " вышел с сервера", CONFIG.Colors.Bad)
        stopWork(true)
        setStatus("Покупатель вышел с сервера", CONFIG.Colors.Bad)
    end
end))

--[[
    ================================================================
    ЧТО ПРОВЕРИТЬ ПОД ТЕКУЩУЮ ВЕРСИЮ ИГРЫ
    ================================================================
    1. Remote инвентаря: CONFIG.CommRemote / CONFIG.InventoryCommand.
       Remote Spy → открой инвентарь в игре → найди InvokeServer к
       ReplicatedStorage.Remotes.CommF_ с аргументом "getInventory".
    2. Remote трейда: CONFIG.TradeRemote и CONFIG.TradeCommands.
       Remote Spy → вручную положи фрукт / нажми Accept / Cancel в трейде →
       скопируй имя remote'а и аргументы (первый аргумент = команда).
    3. Окно трейда: CONFIG.TradeGui.* (имена фреймов, сторон, лейбла с ником, кнопок).
       Dex → PlayerGui во время открытого трейда.
    4. Столы: CONFIG.Tables.FolderPaths. Dex → Workspace → найди модель стола с Seat.
       Или заполни CONFIG.FallbackTablePositions.
    5. Тип фрукта в инвентаре: CONFIG.FruitTypes (поле Type у элементов getInventory).
]]
