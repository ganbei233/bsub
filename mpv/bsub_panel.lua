-- bsub_panel.lua: Mouse & keyboard mpv control panel for progressive bilingual subtitle translation
-- Features:
--   - Full mouse support (click, hover highlight, scroll wheel adjust, click outside / ✕ to close)
--   - 3 tabs: Translation & Source Track | Chinese Subtitle Style | English/Source Subtitle Style
--   - Independent ZH & EN subtitle settings (visibility, font, size, color, vertical position, outline)
--   - Source subtitle track picker (defaults to English)
--   - Auto-persistent config (~/.config/mpv/script-opts/bsub_panel.conf)
--   - Watch-while-translating with fast-start + full episode context/glossary + local cache
-- Hotkeys:
--   Ctrl+b : Toggle BSub Control Panel
--   Ctrl+t : Quick-start / resume progressive translation from current position

local mp = require("mp")
local options = require("mp.options")
local utils = require("mp.utils")
local has_input, mp_input = pcall(require, "mp.input")

local opts = {
    bsub_bin = "bsub",
    provider = "deepseek",
    api_key = "",
    base_url = "https://api.deepseek.com",
    model = "deepseek-chat",
    preset = "cinema",
    -- Independent Chinese subtitle settings
    zh_show = true,
    zh_font = "PingFang SC",
    zh_size = 58,
    zh_color = "#FFFFFF",
    zh_pos_pct = 8.0,
    zh_outline = 2.2,
    -- Independent English/source subtitle settings
    en_show = true,
    en_font = "Helvetica Neue",
    en_size = 38,
    en_color = "#FFF2CC",
    en_pos_pct = 2.5,
    en_outline = 2.0,
    -- Streaming translation settings
    batch_size = 20,
    context_window = 20,
    workers = 6,
}
options.read_options(opts, "bsub_panel")

local MODELS = { "deepseek-chat", "deepseek-flash", "deepseek-reasoner" }
local ZH_FONTS = { "PingFang SC", "Hiragino Sans GB", "Songti SC", "Kaiti SC", "STHeiti", "Heiti SC" }
local EN_FONTS = { "Helvetica Neue", "SF Pro Text", "Arial", "Avenir Next", "Georgia", "Verdana", "PingFang SC" }
local COLOR_PALETTE = {
    { name = "纯白", hex = "#FFFFFF" },
    { name = "奶油白", hex = "#FFF2CC" },
    { name = "暖黄", hex = "#FFE28A" },
    { name = "亮黄", hex = "#FFD43B" },
    { name = "浅灰", hex = "#DCDCDC" },
    { name = "淡蓝", hex = "#B8E4FF" },
    { name = "薄荷绿", hex = "#C3F5D5" },
    { name = "柔粉", hex = "#FFD0DC" },
}

local TABS = {
    { id = 1, title = "翻译与源字幕" },
    { id = 2, title = "中文字幕" },
    { id = 3, title = "英文字幕" },
}

local state = {
    panel_open = false,
    bindings_active = false,
    active_tab = 1,
    selected = 1,
    hover_id = nil,
    hitboxes = {},
    translating = false,
    proc = nil,
    render_proc = nil,
    poll_timer = nil,
    rerender_timer = nil,
    status_text = "就绪",
    translated = 0,
    total = 0,
    last_reloaded_count = -1,
    notified_first_batch = false,
    -- Source track selection (per-video; 1 = "auto (prefer English)")
    source_choice_idx = 1,
    open_dropdown_key = nil,
    dropdown_scroll = 0,
    user_context = "",
    -- Active job paths
    current_source = nil,
    current_en_track = nil,
    current_out_ass = nil,
    current_cache = nil,
    current_status_file = nil,
}

local overlay = mp.create_osd_overlay("ass-events")

local function conf_path()
    return mp.command_native({ "expand-path", "~~/script-opts/bsub_panel.conf" })
end

local function bool_str(b)
    return b and "yes" or "no"
end

local function save_config()
    local path = conf_path()
    if not path then return end
    local lines = {
        "# bsub_panel configuration (auto-saved by bsub_panel.lua)",
        "bsub_bin=" .. tostring(opts.bsub_bin),
        "provider=" .. tostring(opts.provider),
        "api_key=" .. tostring(opts.api_key),
        "base_url=" .. tostring(opts.base_url),
        "model=" .. tostring(opts.model),
        "preset=" .. tostring(opts.preset),
        "zh_show=" .. bool_str(opts.zh_show),
        "zh_font=" .. tostring(opts.zh_font),
        "zh_size=" .. tostring(opts.zh_size),
        "zh_color=" .. tostring(opts.zh_color),
        "zh_pos_pct=" .. string.format("%.1f", opts.zh_pos_pct),
        "zh_outline=" .. string.format("%.1f", opts.zh_outline),
        "en_show=" .. bool_str(opts.en_show),
        "en_font=" .. tostring(opts.en_font),
        "en_size=" .. tostring(opts.en_size),
        "en_color=" .. tostring(opts.en_color),
        "en_pos_pct=" .. string.format("%.1f", opts.en_pos_pct),
        "en_outline=" .. string.format("%.1f", opts.en_outline),
        "batch_size=" .. tostring(opts.batch_size),
        "context_window=" .. tostring(opts.context_window),
        "workers=" .. tostring(opts.workers),
    }
    local tmp_path = path .. ".tmp"
    local f = io.open(tmp_path, "w")
    if f then
        f:write(table.concat(lines, "\n") .. "\n")
        f:close()
        os.rename(tmp_path, path)
    end
end

local function mask_key(k)
    if not k or k == "" then return "未设置 (点击填入)" end
    if #k <= 8 then return "****" end
    return k:sub(1, 5) .. "****" .. k:sub(-4)
end

local function cycle_list(list, current, delta)
    local idx = 1
    for i, v in ipairs(list) do
        if v == current then
            idx = i
            break
        end
    end
    return list[((idx - 1 + delta) % #list) + 1]
end

local function hex_to_ass_bgr(hex)
    local s = tostring(hex or "#FFFFFF"):gsub("^#", ""):upper()
    if #s == 6 and s:match("^[0-9A-F]+$") then
        local r, g, b = s:sub(1, 2), s:sub(3, 4), s:sub(5, 6)
        return "&H" .. b .. g .. r .. "&"
    end
    return "&HFFFFFF&"
end

local function color_label(hex)
    local norm = tostring(hex or "#FFFFFF"):upper()
    for _, c in ipairs(COLOR_PALETTE) do
        if c.hex == norm then
            return c.name .. " " .. c.hex
        end
    end
    return norm
end

local function cycle_color(current_hex, delta)
    local norm = tostring(current_hex or "#FFFFFF"):upper()
    local idx = 1
    for i, c in ipairs(COLOR_PALETTE) do
        if c.hex == norm then
            idx = i
            break
        end
    end
    return COLOR_PALETTE[((idx - 1 + delta) % #COLOR_PALETTE) + 1].hex
end

local function normalize_hex(input_str)
    local s = tostring(input_str or ""):gsub("%s+", ""):upper()
    if not s:match("^#") then s = "#" .. s end
    if s:match("^#[0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F][0-9A-F]$") then
        return s
    end
    return nil
end

local function to_abs_path(p)
    if not p or p == "" then return p end
    if p:match("^/") or p:match("^%a:[/\\]") or p:match("^%w+://") then
        return p
    end
    local wd = mp.get_property("working-directory")
    if wd and wd ~= "" then
        return utils.join_path(wd, p)
    end
    return p
end

local function split_dir_stem(filepath)
    local dir, fname = utils.split_path(filepath)
    local stem = fname:gsub("%.[^%.]+$", "")
    return dir, stem
end

local function file_exists(path)
    if not path then return false end
    local f = io.open(path, "r")
    if f then
        f:close()
        return true
    end
    return false
end

local function read_json_file(path)
    if not path then return nil end
    local f = io.open(path, "r")
    if not f then return nil end
    local content = f:read("*a")
    f:close()
    if not content or content == "" then return nil end
    return utils.parse_json(content)
end

local function is_bitmap_codec(codec)
    local c = tostring(codec or ""):lower()
    return c == "hdmv_pgs_subtitle" or c == "pgssub" or c == "dvd_subtitle" or c == "dvdsub" or c == "dvb_subtitle"
end

local function is_english_track(t)
    local lang = tostring(t.lang or ""):lower()
    local title = tostring(t.title or ""):lower()
    if lang == "en" or lang == "eng" or lang:match("^en%-") then return true end
    if title:find("english", 1, true) or title:find("英文", 1, true) or title:find("英语", 1, true) then return true end
    return false
end

local function get_source_choices()
    local choices = {
        { kind = "auto", label = "自动 (默认英文)" },
    }
    local tracks = mp.get_property_native("track-list") or {}
    for _, t in ipairs(tracks) do
        if t.type == "sub" and not is_bitmap_codec(t.codec) then
            local ext_file = t["external-filename"]
            if not (t.external and ext_file and ext_file:match("%.bsub%.ass$")) then
                local label
                if t.external and ext_file then
                    local _, fname = utils.split_path(ext_file)
                    if #fname > 24 then fname = fname:sub(1, 21) .. "..." end
                    label = string.format("#%d [外挂] %s", t.id, fname)
                else
                    local lang = t.lang and ("[" .. t.lang .. "]") or "[?]"
                    local title = (t.title and t.title ~= "") and (" " .. t.title) or ""
                    if #title > 18 then title = title:sub(1, 16) .. "…" end
                    label = string.format("#%d %s%s", t.id, lang, title)
                end
                table.insert(choices, {
                    kind = t.external and "external" or "embedded",
                    id = t.id,
                    ff_index = t["ff-index"],
                    external_filename = ext_file,
                    lang = t.lang,
                    title = t.title,
                    selected = t.selected,
                    label = label,
                })
            end
        end
    end
    return choices
end

local function get_current_source_choice()
    local choices = get_source_choices()
    if state.source_choice_idx < 1 or state.source_choice_idx > #choices then
        state.source_choice_idx = 1
    end
    return choices[state.source_choice_idx], choices
end

local function resolve_target_paths()
    local raw_video = mp.get_property("path")
    if not raw_video or raw_video:match("^https?://") then
        return nil, nil, nil, nil, nil, "仅支持本地视频文件"
    end
    local video_path = to_abs_path(raw_video)

    local choice, choices = get_current_source_choice()
    local source = video_path
    local en_track = nil
    local cache_suffix = ""

    if choice.kind == "external" and choice.external_filename then
        source = to_abs_path(choice.external_filename)
        en_track = nil
        cache_suffix = ".ext" .. tostring(choice.id)
    elseif choice.kind == "embedded" and choice.ff_index ~= nil then
        source = video_path
        en_track = tonumber(choice.ff_index)
        cache_suffix = ".t" .. tostring(en_track)
    else
        -- Auto mode: prefer non-SDH English track first, then any English track, then currently selected non-bsub track
        local best_en = nil
        local fallback_sel = nil
        for i = 2, #choices do
            local c = choices[i]
            if is_english_track(c) then
                local title_low = tostring(c.title or ""):lower()
                local is_sdh = title_low:find("sdh", 1, true) or title_low:find("cc", 1, true)
                if not best_en or (best_en._sdh and not is_sdh) then
                    best_en = c
                    best_en._sdh = is_sdh
                end
            end
            if c.selected then
                fallback_sel = c
            end
        end
        local picked = best_en or fallback_sel
        if picked then
            if picked.kind == "external" and picked.external_filename then
                source = to_abs_path(picked.external_filename)
                en_track = nil
            elseif picked.kind == "embedded" and picked.ff_index ~= nil then
                source = video_path
                en_track = tonumber(picked.ff_index)
            end
        end
    end

    local dir, stem = split_dir_stem(video_path)
    local out_ass = utils.join_path(dir, stem .. ".bsub.ass")
    local cache_file = utils.join_path(dir, "." .. stem .. cache_suffix .. ".bsub_cache.json")
    local status_file = utils.join_path(dir, "." .. stem .. ".bsub_status.json")
    return source, en_track, out_ass, cache_file, status_file, nil
end

local function select_or_reload_ass(out_ass)
    if not file_exists(out_ass) then return end
    local tracks = mp.get_property_native("track-list") or {}
    for _, t in ipairs(tracks) do
        if t.type == "sub" and t.external and t["external-filename"] == out_ass then
            if not t.selected then
                mp.set_property_number("sid", t.id)
            end
            mp.commandv("sub-reload")
            return
        end
    end
    mp.commandv("sub-add", out_ass, "select")
end

local render_panel -- forward declaration
local suspend_panel_bindings -- forward declaration
local resume_panel_bindings -- forward declaration

local function pct_to_margin_v(pct)
    local p = math.max(0, math.min(95, tonumber(pct) or 0))
    return math.floor(1080 * p / 100 + 0.5)
end

local function build_bsub_args(source, en_track, out_ass, cache_file, status_file, render_only)
    local args = {
        opts.bsub_bin,
        "stream",
        source,
        "-o", out_ass,
        "--preset", tostring(opts.preset),
        "--zh-font", tostring(opts.zh_font),
        "--en-font", tostring(opts.en_font),
        "--zh-size", tostring(opts.zh_size),
        "--en-size", tostring(opts.en_size),
        "--zh-color", tostring(opts.zh_color),
        "--en-color", tostring(opts.en_color),
        "--zh-margin-v", tostring(pct_to_margin_v(opts.zh_pos_pct)),
        "--en-margin-v", tostring(pct_to_margin_v(opts.en_pos_pct)),
        "--zh-outline", string.format("%.1f", opts.zh_outline),
        "--en-outline", string.format("%.1f", opts.en_outline),
        "--provider", tostring(opts.provider),
        "--model", tostring(opts.model),
        "--base-url", tostring(opts.base_url),
        "--batch-size", tostring(opts.batch_size),
        "--context-window", tostring(opts.context_window),
        "--workers", tostring(opts.workers),
        "--cache-file", cache_file,
        "--status-file", status_file,
    }
    local cpath = conf_path()
    if cpath and cpath ~= "" then
        table.insert(args, "--style-conf")
        table.insert(args, cpath)
    end
    if not opts.zh_show then
        table.insert(args, "--hide-zh")
    end
    if not opts.en_show then
        table.insert(args, "--hide-en")
    end
    if state.user_context and state.user_context ~= "" then
        table.insert(args, "--context")
        table.insert(args, tostring(state.user_context))
    end
    if opts.api_key and opts.api_key ~= "" then
        table.insert(args, "--api-key")
        table.insert(args, tostring(opts.api_key))
    end
    if en_track ~= nil then
        table.insert(args, "--en-track")
        table.insert(args, tostring(en_track))
    end
    if render_only then
        table.insert(args, "--render-only")
    else
        local pos = mp.get_property_number("time-pos", 0) or 0
        local start_ms = math.max(0, math.floor(pos * 1000))
        table.insert(args, "--start-ms")
        table.insert(args, tostring(start_ms))
    end
    return args
end

local function stop_poll_timer()
    if state.poll_timer then
        state.poll_timer:kill()
        state.poll_timer = nil
    end
end

local function stop_translation(silent)
    stop_poll_timer()
    if state.proc then
        mp.abort_async_command(state.proc)
        state.proc = nil
    end
    state.translating = false
    if not silent then
        state.status_text = "已停止 (进度已缓存)"
        mp.osd_message("BSub: 已停止后台翻译，已译内容已缓存", 2.5)
        if state.panel_open then render_panel() end
    end
end

local function run_style_rerender_now()
    local src, trk, out_ass, cache_f, status_f = resolve_target_paths()
    if not src then return end
    if not file_exists(out_ass) and not file_exists(cache_f) then
        return
    end
    state.current_source = src
    state.current_en_track = trk
    state.current_out_ass = out_ass
    state.current_cache = cache_f
    state.current_status_file = status_f

    if state.render_proc then
        mp.abort_async_command(state.render_proc)
        state.render_proc = nil
    end
    local args = build_bsub_args(src, trk, out_ass, cache_f, status_f, true)
    state.render_proc = mp.command_native_async({
        name = "subprocess",
        args = args,
        playback_only = false,
        capture_stdout = true,
        capture_stderr = true,
    }, function(success, res)
        state.render_proc = nil
        if success and res and res.status == 0 then
            select_or_reload_ass(out_ass)
        end
    end)
end

local function schedule_style_rerender()
    -- Debounce rapid clicks / scroll-wheel ticks (120ms) for silky smooth updates
    if state.rerender_timer then
        state.rerender_timer:kill()
    end
    state.rerender_timer = mp.add_timeout(0.12, function()
        state.rerender_timer = nil
        run_style_rerender_now()
    end)
end

local function poll_status()
    if not state.current_status_file then return end
    local info = read_json_file(state.current_status_file)
    if not info then return end

    local tr = tonumber(info.translated) or 0
    local tot = tonumber(info.total) or 0
    state.translated = tr
    state.total = tot

    if info.state == "extracting" then
        state.status_text = "正在提取字幕..."
    elseif info.state == "translating" then
        local pct = tot > 0 and math.floor((tr / tot) * 100) or 0
        state.status_text = string.format("边看边译 %d/%d (%d%%)", tr, tot, pct)
        if tr ~= state.last_reloaded_count and file_exists(state.current_out_ass) then
            state.last_reloaded_count = tr
            select_or_reload_ass(state.current_out_ass)
            if not state.notified_first_batch and tr > 0 then
                state.notified_first_batch = true
                if not state.panel_open then
                    mp.osd_message(string.format("BSub: 首批字幕已就绪 (%d/%d)，后台继续翻译中...", tr, tot), 2.5)
                end
            end
        end
    elseif info.state == "done" then
        state.status_text = string.format("✓ 已完成 %d/%d (已缓存)", tr, tot)
        if tr ~= state.last_reloaded_count and file_exists(state.current_out_ass) then
            state.last_reloaded_count = tr
            select_or_reload_ass(state.current_out_ass)
        end
    elseif info.state == "error" then
        state.status_text = "错误: " .. tostring(info.error or "未知错误"):sub(1, 32)
    end

    if state.panel_open then
        render_panel()
    end
end

local function start_translation()
    if state.translating then
        mp.osd_message("BSub: 正在翻译中 (" .. state.status_text .. ")", 2)
        return
    end
    if not opts.api_key or opts.api_key == "" then
        state.status_text = "请先填入 DeepSeek API Key"
        mp.osd_message("BSub: 请先填入 DeepSeek API Key", 3)
        if state.panel_open then render_panel() end
        return
    end

    local src, trk, out_ass, cache_f, status_f, err = resolve_target_paths()
    if err then
        state.status_text = err
        mp.osd_message("BSub: " .. err, 3)
        if state.panel_open then render_panel() end
        return
    end

    state.current_source = src
    state.current_en_track = trk
    state.current_out_ass = out_ass
    state.current_cache = cache_f
    state.current_status_file = status_f
    state.last_reloaded_count = -1
    state.notified_first_batch = false
    state.translating = true
    state.status_text = "正在启动 (提取剧情与首段)..."
    if state.panel_open then render_panel() end
    mp.osd_message("BSub: 开始从当前位置边看边译...", 2.5)

    local args = build_bsub_args(src, trk, out_ass, cache_f, status_f, false)
    stop_poll_timer()
    state.poll_timer = mp.add_periodic_timer(1.2, poll_status)

    state.proc = mp.command_native_async({
        name = "subprocess",
        args = args,
        playback_only = false,
        capture_stdout = true,
        capture_stderr = true,
    }, function(success, res)
        state.proc = nil
        state.translating = false
        stop_poll_timer()
        poll_status()
        if success and res and res.status == 0 then
            select_or_reload_ass(out_ass)
            mp.osd_message("BSub: 字幕翻译完成并已缓存 ✓", 3)
        else
            local err_msg = (res and res.stderr and res.stderr:gsub("%s+$", "")) or "翻译中断或失败"
            state.status_text = "失败: " .. err_msg:sub(1, 52)
            mp.osd_message("BSub: " .. err_msg:sub(1, 140), 5)
        end
        if state.panel_open then render_panel() end
    end)
end

local function clear_current_cache()
    stop_translation(true)
    local _, _, _, cache_f, status_f, err = resolve_target_paths()
    if err then
        mp.osd_message("BSub: " .. err, 2.5)
        return
    end
    local removed = false
    if cache_f and file_exists(cache_f) then
        os.remove(cache_f)
        removed = true
    end
    if status_f and file_exists(status_f) then
        os.remove(status_f)
    end
    state.status_text = removed and "已清除缓存，可重新翻译" or "当前无缓存文件"
    mp.osd_message("BSub: " .. state.status_text, 2.5)
    if state.panel_open then render_panel() end
end

local function prompt_text(prompt_label, default_val, on_submit)
    if not has_input then
        mp.osd_message("BSub: 当前 mpv 不支持输入框，请编辑 " .. tostring(conf_path()), 4)
        return
    end
    state.open_dropdown_key = nil
    suspend_panel_bindings()
    mp_input.get({
        prompt = prompt_label,
        default_text = default_val or "",
        submit = function(text)
            mp_input.terminate()
            if text ~= nil then
                on_submit(text:gsub("^%s+", ""):gsub("%s+$", ""))
            end
        end,
        closed = function()
            if state.panel_open then
                resume_panel_bindings()
                render_panel()
            end
        end,
    })
end

local function make_list_dropdown_choices(list, current, custom_label)
    local choices = {}
    local sel_idx = 1
    local found = false
    for i, val in ipairs(list) do
        table.insert(choices, { label = val, value = val })
        if val == current then
            sel_idx = i
            found = true
        end
    end
    if not found and current and current ~= "" then
        table.insert(choices, 1, { label = current, value = current })
        sel_idx = 1
    end
    table.insert(choices, { label = custom_label, custom = true })
    return choices, sel_idx
end

local function make_color_dropdown_choices(current_hex)
    local norm = tostring(current_hex or "#FFFFFF"):upper()
    local choices = {}
    local sel_idx = 1
    local found = false
    for i, c in ipairs(COLOR_PALETTE) do
        table.insert(choices, {
            label = c.name .. " " .. c.hex,
            hex = c.hex,
            swatch_hex = c.hex,
        })
        if c.hex == norm then
            sel_idx = i
            found = true
        end
    end
    if not found then
        table.insert(choices, 1, {
            label = "自定义 " .. norm,
            hex = norm,
            swatch_hex = norm,
        })
        sel_idx = 1
    end
    table.insert(choices, { label = "手动输入 #RRGGBB...", custom = true })
    return choices, sel_idx
end

-- Build items for each tab
local function get_tab_items(tab_id)
    if tab_id == 1 then
        local cur_choice, all_choices = get_current_source_choice()
        local model_choices, model_idx = make_list_dropdown_choices(MODELS, opts.model, "手动输入其他模型...")
        return {
            {
                label = state.translating and "● 正在后台翻译..." or "▶ 开始 / 继续边看边译",
                value = state.status_text,
                kind = "action",
                on_enter = function() start_translation() end,
            },
            {
                label = "■ 停止后台翻译",
                value = state.translating and "运行中 (点击停止)" or "空闲",
                kind = "action",
                on_enter = function() stop_translation(false) end,
            },
            {
                label = "源字幕轨",
                dd_key = "source_track",
                value = cur_choice.label,
                kind = "dropdown",
                choices = all_choices,
                selected_idx = state.source_choice_idx,
                on_select = function(idx)
                    state.source_choice_idx = idx
                    state.open_dropdown_key = nil
                end,
                on_adjust = function(d)
                    local n = #all_choices
                    if n > 0 then
                        state.source_choice_idx = ((state.source_choice_idx - 1 + d) % n) + 1
                    end
                end,
            },
            {
                label = "剧情 / 片名提示",
                value = (state.user_context ~= "" and state.user_context:sub(1, 22)) or "自动识别 (点击补充)",
                kind = "action",
                on_enter = function()
                    prompt_text("片名/风格提示 (如: 喜剧/粗口/古装): ", state.user_context, function(val)
                        state.user_context = val
                        mp.osd_message("BSub: 上下文提示已更新", 2)
                    end)
                end,
            },
            {
                label = "DeepSeek API Key",
                value = mask_key(opts.api_key),
                kind = "action",
                on_enter = function()
                    prompt_text("DeepSeek API Key: ", opts.api_key, function(val)
                        opts.api_key = val
                        save_config()
                        mp.osd_message("BSub: API Key 已保存", 2)
                    end)
                end,
            },
            {
                label = "翻译模型",
                dd_key = "model",
                value = tostring(opts.model),
                kind = "dropdown",
                choices = model_choices,
                selected_idx = model_idx,
                on_select = function(_, choice)
                    state.open_dropdown_key = nil
                    if choice.custom then
                        prompt_text("输入模型名称: ", opts.model, function(val)
                            if val ~= "" then
                                opts.model = val
                                save_config()
                            end
                        end)
                    elseif choice.value then
                        opts.model = choice.value
                        save_config()
                    end
                end,
                on_adjust = function(d)
                    opts.model = cycle_list(MODELS, opts.model, d)
                    save_config()
                end,
            },
            {
                label = "清除本集翻译缓存",
                value = "重翻用新上下文",
                kind = "action",
                on_enter = function() clear_current_cache() end,
            },
        }
    elseif tab_id == 2 then
        local zh_font_choices, zh_font_idx = make_list_dropdown_choices(ZH_FONTS, opts.zh_font, "手动输入其他字体...")
        local zh_color_choices, zh_color_idx = make_color_dropdown_choices(opts.zh_color)
        return {
            {
                label = "显示中文字幕",
                value = opts.zh_show and "● 开启" or "○ 已隐藏",
                is_on = opts.zh_show,
                kind = "toggle",
                on_toggle = function()
                    opts.zh_show = not opts.zh_show
                    save_config()
                    schedule_style_rerender()
                end,
            },
            {
                label = "中文字体",
                dd_key = "zh_font",
                value = tostring(opts.zh_font),
                kind = "dropdown",
                choices = zh_font_choices,
                selected_idx = zh_font_idx,
                on_select = function(_, choice)
                    state.open_dropdown_key = nil
                    if choice.custom then
                        prompt_text("输入中文字体名: ", opts.zh_font, function(val)
                            if val ~= "" then
                                opts.zh_font = val
                                save_config()
                                schedule_style_rerender()
                            end
                        end)
                    elseif choice.value then
                        opts.zh_font = choice.value
                        save_config()
                        schedule_style_rerender()
                    end
                end,
                on_adjust = function(d)
                    opts.zh_font = cycle_list(ZH_FONTS, opts.zh_font, d)
                    save_config()
                    schedule_style_rerender()
                end,
            },
            {
                label = "中文字号",
                value = string.format("%d pt", opts.zh_size),
                kind = "adjust",
                on_adjust = function(d)
                    opts.zh_size = math.max(20, math.min(120, opts.zh_size + d * 2))
                    save_config()
                    schedule_style_rerender()
                end,
                on_enter = function()
                    prompt_text("输入中文字号 (20-120): ", tostring(opts.zh_size), function(val)
                        local num = tonumber((val:gsub("[^%d%.]", "")))
                        if num then
                            opts.zh_size = math.max(20, math.min(120, math.floor(num + 0.5)))
                            save_config()
                            schedule_style_rerender()
                        else
                            mp.osd_message("请输入有效数字 (20-120)", 2)
                        end
                    end)
                end,
            },
            {
                label = "中文颜色",
                dd_key = "zh_color",
                value = color_label(opts.zh_color),
                swatch_hex = opts.zh_color,
                kind = "dropdown",
                choices = zh_color_choices,
                selected_idx = zh_color_idx,
                on_select = function(_, choice)
                    state.open_dropdown_key = nil
                    if choice.custom then
                        prompt_text("输入中文颜色 (#RRGGBB): ", opts.zh_color, function(val)
                            local norm = normalize_hex(val)
                            if norm then
                                opts.zh_color = norm
                                save_config()
                                schedule_style_rerender()
                            else
                                mp.osd_message("颜色格式无效，请输入如 #FFFFFF", 2.5)
                            end
                        end)
                    elseif choice.hex then
                        opts.zh_color = choice.hex
                        save_config()
                        schedule_style_rerender()
                    end
                end,
                on_adjust = function(d)
                    opts.zh_color = cycle_color(opts.zh_color, d)
                    save_config()
                    schedule_style_rerender()
                end,
            },
            {
                label = "中文垂直位置",
                value = string.format("距底 %.1f%%", opts.zh_pos_pct),
                kind = "adjust",
                on_adjust = function(d)
                    opts.zh_pos_pct = math.max(0.0, math.min(95.0, math.floor((opts.zh_pos_pct + d * 1.0) * 10 + 0.5) / 10))
                    save_config()
                    schedule_style_rerender()
                end,
                on_enter = function()
                    prompt_text("输入中文距底部百分比 (0-95): ", string.format("%.1f", opts.zh_pos_pct), function(val)
                        local num = tonumber((val:gsub("[^%d%.]", "")))
                        if num then
                            opts.zh_pos_pct = math.max(0.0, math.min(95.0, math.floor(num * 10 + 0.5) / 10))
                            save_config()
                            schedule_style_rerender()
                        else
                            mp.osd_message("请输入有效百分比 (0-95)", 2)
                        end
                    end)
                end,
            },
            {
                label = "中文描边粗细",
                value = string.format("%.1f", opts.zh_outline),
                kind = "adjust",
                on_adjust = function(d)
                    opts.zh_outline = math.max(0.0, math.min(6.0, math.floor((opts.zh_outline + d * 0.2) * 10 + 0.5) / 10))
                    save_config()
                    schedule_style_rerender()
                end,
                on_enter = function()
                    prompt_text("输入中文描边粗细 (0-6): ", string.format("%.1f", opts.zh_outline), function(val)
                        local num = tonumber((val:gsub("[^%d%.]", "")))
                        if num then
                            opts.zh_outline = math.max(0.0, math.min(6.0, math.floor(num * 10 + 0.5) / 10))
                            save_config()
                            schedule_style_rerender()
                        else
                            mp.osd_message("请输入有效数字 (0-6)", 2)
                        end
                    end)
                end,
            },
            {
                label = "恢复中文默认样式",
                value = "PingFang SC · 58pt · 8.0%",
                kind = "action",
                on_enter = function()
                    opts.zh_show = true
                    opts.zh_font = "PingFang SC"
                    opts.zh_size = 58
                    opts.zh_color = "#FFFFFF"
                    opts.zh_pos_pct = 8.0
                    opts.zh_outline = 2.2
                    save_config()
                    schedule_style_rerender()
                    mp.osd_message("BSub: 已恢复中文字幕默认样式", 2)
                end,
            },
        }
    else
        local en_font_choices, en_font_idx = make_list_dropdown_choices(EN_FONTS, opts.en_font, "手动输入其他字体...")
        local en_color_choices, en_color_idx = make_color_dropdown_choices(opts.en_color)
        return {
            {
                label = "显示英文字幕",
                value = opts.en_show and "● 开启" or "○ 已隐藏",
                is_on = opts.en_show,
                kind = "toggle",
                on_toggle = function()
                    opts.en_show = not opts.en_show
                    save_config()
                    schedule_style_rerender()
                end,
            },
            {
                label = "英文字体",
                dd_key = "en_font",
                value = tostring(opts.en_font),
                kind = "dropdown",
                choices = en_font_choices,
                selected_idx = en_font_idx,
                on_select = function(_, choice)
                    state.open_dropdown_key = nil
                    if choice.custom then
                        prompt_text("输入英文字体名: ", opts.en_font, function(val)
                            if val ~= "" then
                                opts.en_font = val
                                save_config()
                                schedule_style_rerender()
                            end
                        end)
                    elseif choice.value then
                        opts.en_font = choice.value
                        save_config()
                        schedule_style_rerender()
                    end
                end,
                on_adjust = function(d)
                    opts.en_font = cycle_list(EN_FONTS, opts.en_font, d)
                    save_config()
                    schedule_style_rerender()
                end,
            },
            {
                label = "英文字号",
                value = string.format("%d pt", opts.en_size),
                kind = "adjust",
                on_adjust = function(d)
                    opts.en_size = math.max(16, math.min(100, opts.en_size + d * 2))
                    save_config()
                    schedule_style_rerender()
                end,
                on_enter = function()
                    prompt_text("输入英文字号 (16-100): ", tostring(opts.en_size), function(val)
                        local num = tonumber((val:gsub("[^%d%.]", "")))
                        if num then
                            opts.en_size = math.max(16, math.min(100, math.floor(num + 0.5)))
                            save_config()
                            schedule_style_rerender()
                        else
                            mp.osd_message("请输入有效数字 (16-100)", 2)
                        end
                    end)
                end,
            },
            {
                label = "英文颜色",
                dd_key = "en_color",
                value = color_label(opts.en_color),
                swatch_hex = opts.en_color,
                kind = "dropdown",
                choices = en_color_choices,
                selected_idx = en_color_idx,
                on_select = function(_, choice)
                    state.open_dropdown_key = nil
                    if choice.custom then
                        prompt_text("输入英文颜色 (#RRGGBB): ", opts.en_color, function(val)
                            local norm = normalize_hex(val)
                            if norm then
                                opts.en_color = norm
                                save_config()
                                schedule_style_rerender()
                            else
                                mp.osd_message("颜色格式无效，请输入如 #FFF2CC", 2.5)
                            end
                        end)
                    elseif choice.hex then
                        opts.en_color = choice.hex
                        save_config()
                        schedule_style_rerender()
                    end
                end,
                on_adjust = function(d)
                    opts.en_color = cycle_color(opts.en_color, d)
                    save_config()
                    schedule_style_rerender()
                end,
            },
            {
                label = "英文垂直位置",
                value = string.format("距底 %.1f%%", opts.en_pos_pct),
                kind = "adjust",
                on_adjust = function(d)
                    opts.en_pos_pct = math.max(0.0, math.min(95.0, math.floor((opts.en_pos_pct + d * 1.0) * 10 + 0.5) / 10))
                    save_config()
                    schedule_style_rerender()
                end,
                on_enter = function()
                    prompt_text("输入英文距底部百分比 (0-95): ", string.format("%.1f", opts.en_pos_pct), function(val)
                        local num = tonumber((val:gsub("[^%d%.]", "")))
                        if num then
                            opts.en_pos_pct = math.max(0.0, math.min(95.0, math.floor(num * 10 + 0.5) / 10))
                            save_config()
                            schedule_style_rerender()
                        else
                            mp.osd_message("请输入有效百分比 (0-95)", 2)
                        end
                    end)
                end,
            },
            {
                label = "英文描边粗细",
                value = string.format("%.1f", opts.en_outline),
                kind = "adjust",
                on_adjust = function(d)
                    opts.en_outline = math.max(0.0, math.min(6.0, math.floor((opts.en_outline + d * 0.2) * 10 + 0.5) / 10))
                    save_config()
                    schedule_style_rerender()
                end,
                on_enter = function()
                    prompt_text("输入英文描边粗细 (0-6): ", string.format("%.1f", opts.en_outline), function(val)
                        local num = tonumber((val:gsub("[^%d%.]", "")))
                        if num then
                            opts.en_outline = math.max(0.0, math.min(6.0, math.floor(num * 10 + 0.5) / 10))
                            save_config()
                            schedule_style_rerender()
                        else
                            mp.osd_message("请输入有效数字 (0-6)", 2)
                        end
                    end)
                end,
            },
            {
                label = "恢复英文默认样式",
                value = "Helvetica Neue · 38pt · 2.5%",
                kind = "action",
                on_enter = function()
                    opts.en_show = true
                    opts.en_font = "Helvetica Neue"
                    opts.en_size = 38
                    opts.en_color = "#FFF2CC"
                    opts.en_pos_pct = 2.5
                    opts.en_outline = 2.0
                    save_config()
                    schedule_style_rerender()
                    mp.osd_message("BSub: 已恢复英文字幕默认样式", 2)
                end,
            },
        }
    end
end

local function ass_escape(str)
    return tostring(str):gsub("\\", "\\\\"):gsub("{", "\\{"):gsub("}", "\\}")
end

local function rect_ass(x, y, w, h, color, alpha, bord_color, bord_alpha, bord)
    return string.format(
        "{\\an7\\pos(%.1f,%.1f)\\bord%.1f\\shad0\\1c%s\\1a%s\\3c%s\\3a%s\\p1}m 0 0 l %.1f 0 l %.1f %.1f l 0 %.1f{\\p0}",
        x, y, bord or 0, color, alpha, bord_color or color, bord_alpha or "&HFF&", w, w, h, h
    )
end

local function add_hitbox(id, x1, y1, x2, y2, on_click, on_wheel)
    table.insert(state.hitboxes, {
        id = id,
        x1 = x1,
        y1 = y1,
        x2 = x2,
        y2 = y2,
        on_click = on_click,
        on_wheel = on_wheel,
    })
end

local close_panel -- forward declaration

render_panel = function()
    if not state.panel_open then
        overlay:remove()
        return
    end

    local dim = mp.get_property_native("osd-dimensions") or { w = 1280, h = 720 }
    local osd_w = (dim.w and dim.w > 0) and dim.w or 1280
    local osd_h = (dim.h and dim.h > 0) and dim.h or 720
    overlay.res_x = osd_w
    overlay.res_y = osd_h

    local s = math.max(0.85, math.min(3.5, math.min(osd_w / 1280, osd_h / 720)))
    local items = get_tab_items(state.active_tab)
    if state.selected > #items then state.selected = #items end
    if state.selected < 1 then state.selected = 1 end

    -- Keep panel anchored near top-left so bottom subtitles remain unobstructed while tweaking
    local base_h = 56 + 46 + (#items * 52) + 42 + 24
    if base_h * s > osd_h * 0.72 then
        s = (osd_h * 0.72) / base_h
    end

    local pad = 20 * s
    local panel_w = math.min(osd_w - 40 * s, 720 * s)
    local header_h = 56 * s
    local tab_h = 46 * s
    local row_h = 52 * s
    local footer_h = 42 * s
    local panel_h = header_h + tab_h + (#items * row_h) + footer_h + 20 * s
    local x0 = 40 * s
    local y0 = 26 * s

    state.hitboxes = {}
    local lines = {}

    -- Panel background (captures clicks inside panel so they don't close it)
    add_hitbox("panel_bg", x0, y0, x0 + panel_w, y0 + panel_h, function() end, nil)
    table.insert(lines, rect_ass(x0, y0, panel_w, panel_h, "&H161618&", "&H18&", "&H52525C&", "&H28&", 1.5 * s))

    -- Header title
    table.insert(lines, string.format(
        "{\\an7\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\b1\\bord0\\shad0\\1c&HFFFFFF&}BSub 双语字幕面板",
        x0 + pad, y0 + 13 * s, 26 * s
    ))

    -- Close button (✕)
    local close_w = 42 * s
    local close_h = 36 * s
    local close_x = x0 + panel_w - close_w - 12 * s
    local close_y = y0 + 10 * s
    local close_hover = (state.hover_id == "close_btn")
    if close_hover then
        table.insert(lines, rect_ass(close_x, close_y, close_w, close_h, "&H4444AA&", "&H30&"))
    end
    table.insert(lines, string.format(
        "{\\an5\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\b1\\bord0\\shad0\\1c%s}✕",
        close_x + close_w / 2, close_y + close_h / 2, 22 * s, close_hover and "&HFFFFFF&" or "&HBBBBBB&"
    ))
    add_hitbox("close_btn", close_x, close_y, close_x + close_w, close_y + close_h, function()
        close_panel()
    end, nil)

    -- Tab bar
    local tab_y = y0 + header_h
    local tab_inner_w = panel_w - pad * 2
    local tab_gap = 10 * s
    local single_tab_w = (tab_inner_w - tab_gap * (#TABS - 1)) / #TABS
    for i, tab in ipairs(TABS) do
        local tx = x0 + pad + (i - 1) * (single_tab_w + tab_gap)
        local tid = "tab_" .. tostring(i)
        local is_active = (state.active_tab == tab.id)
        local is_hover = (state.hover_id == tid)
        local bg = is_active and "&HAA6B2B&" or (is_hover and "&H3A3A44&" or "&H26262C&")
        local alpha = is_active and "&H12&" or "&H24&"
        local fg = is_active and "&HFFFFFF&" or "&HD0D0D8&"
        table.insert(lines, rect_ass(tx, tab_y, single_tab_w, tab_h - 4 * s, bg, alpha))
        table.insert(lines, string.format(
            "{\\an5\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\b%d\\bord0\\shad0\\1c%s}%s",
            tx + single_tab_w / 2, tab_y + (tab_h - 4 * s) / 2, 20 * s, is_active and 1 or 0, fg, ass_escape(tab.title)
        ))
        add_hitbox(tid, tx, tab_y, tx + single_tab_w, tab_y + tab_h - 4 * s, function()
            state.active_tab = tab.id
            state.selected = 1
            state.open_dropdown_key = nil
            render_panel()
        end, nil)
    end

    -- Rows
    local dropdown_overlay = nil
    local rows_y0 = tab_y + tab_h + 8 * s
    for i, item in ipairs(items) do
        local ry = rows_y0 + (i - 1) * row_h
        local row_id = "row_" .. tostring(i)
        local dec_id = "dec_" .. tostring(i)
        local inc_id = "inc_" .. tostring(i)
        local val_id = "val_" .. tostring(i)
        local dd_id = "dd_btn_" .. tostring(i)

        local is_sel = (i == state.selected)
        local is_row_hover = (
            state.hover_id == row_id
            or state.hover_id == dec_id
            or state.hover_id == inc_id
            or state.hover_id == val_id
            or state.hover_id == dd_id
        )

        if is_sel or is_row_hover then
            local rbg = is_sel and "&H4A3B28&" or "&H2E2E36&"
            local ralpha = is_sel and "&H2C&" or "&H3C&"
            table.insert(lines, rect_ass(x0 + 12 * s, ry + 3 * s, panel_w - 24 * s, row_h - 6 * s, rbg, ralpha))
        end

        -- Label
        table.insert(lines, string.format(
            "{\\an4\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\b%d\\bord0\\shad0\\1c%s}%s",
            x0 + pad + 4 * s, ry + row_h / 2, 21 * s, is_sel and 1 or 0,
            (is_sel or is_row_hover) and "&HFFFFFF&" or "&HE0E0E4&",
            ass_escape(item.label)
        ))

        local wheel_cb = item.on_adjust and function(delta)
            state.selected = i
            item.on_adjust(delta)
            render_panel()
        end or nil

        if item.kind == "dropdown" then
            local ctrl_w = 340 * s
            local btn_h = row_h - 10 * s
            local btn_y = ry + 5 * s
            local box_x = x0 + panel_w - pad - ctrl_w
            local is_dd_open = (state.open_dropdown_key == item.dd_key)
            local dd_hover = (state.hover_id == dd_id)
            local box_bg = is_dd_open and "&H4A3B28&" or (dd_hover and "&H3E3E4A&" or "&H2D2D36&")
            local box_bord = is_dd_open and "&HAA6B2B&" or "&H555562&"

            local val_prefix = ""
            if item.swatch_hex then
                val_prefix = string.format("{\\1c%s}■ {\\1c&H90E8FF&}", hex_to_ass_bgr(item.swatch_hex))
            end

            table.insert(lines, rect_ass(box_x, btn_y, ctrl_w, btn_h, box_bg, "&H14&", box_bord, "&H20&", 1.2 * s))
            table.insert(lines, string.format(
                "{\\an4\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\bord0\\shad0\\1c&H90E8FF&}%s%s",
                box_x + 12 * s, ry + row_h / 2, 19 * s, val_prefix, ass_escape(item.value)
            ))
            table.insert(lines, string.format(
                "{\\an6\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\bord0\\shad0\\1c&HCCCCCC&}%s",
                box_x + ctrl_w - 12 * s, ry + row_h / 2, 16 * s, is_dd_open and "▲" or "▼"
            ))

            add_hitbox(dd_id, x0 + 12 * s, ry + 3 * s, x0 + panel_w - 12 * s, ry + row_h - 3 * s, function()
                state.selected = i
                if is_dd_open then
                    state.open_dropdown_key = nil
                else
                    state.open_dropdown_key = item.dd_key
                    local max_vis = 7
                    local total_c = #(item.choices or {})
                    local max_scroll = math.max(0, total_c - max_vis)
                    state.dropdown_scroll = math.max(0, math.min(max_scroll, (item.selected_idx or 1) - 3))
                end
                render_panel()
            end, wheel_cb)

            if is_dd_open then
                dropdown_overlay = {
                    item = item,
                    x = box_x,
                    y = btn_y + btn_h + 4 * s,
                    w = ctrl_w,
                }
            end
        elseif item.kind == "toggle" then
            local pill_w = 136 * s
            local pill_h = row_h - 14 * s
            local pill_x = x0 + panel_w - pad - pill_w
            local pill_y = ry + 7 * s
            local tog_bg = item.is_on and "&H5A8A3C&" or "&H3A3A44&"
            local tog_bord = item.is_on and "&H78B855&" or "&H555562&"
            table.insert(lines, rect_ass(pill_x, pill_y, pill_w, pill_h, tog_bg, "&H14&", tog_bord, "&H20&", 1.2 * s))
            table.insert(lines, string.format(
                "{\\an5\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\b1\\bord0\\shad0\\1c&HFFFFFF&}%s",
                pill_x + pill_w / 2, ry + row_h / 2, 18.5 * s, ass_escape(item.value)
            ))
            add_hitbox(row_id, x0 + 12 * s, ry + 3 * s, x0 + panel_w - 12 * s, ry + row_h - 3 * s, function()
                state.selected = i
                item.on_toggle()
                render_panel()
            end, nil)
        elseif item.kind == "adjust" then
            local btn_w = 42 * s
            local btn_h = row_h - 12 * s
            local btn_y = ry + 6 * s
            local right_x = x0 + panel_w - pad - btn_w
            local ctrl_w = 330 * s
            local left_x = x0 + panel_w - pad - ctrl_w

            -- Base row hitbox (clicking label selects row)
            add_hitbox(row_id, x0 + 12 * s, ry + 3 * s, left_x, ry + row_h - 3 * s, function()
                state.selected = i
                render_panel()
            end, wheel_cb)

            -- Left ◀ button
            local dec_hover = (state.hover_id == dec_id)
            table.insert(lines, rect_ass(left_x, btn_y, btn_w, btn_h, dec_hover and "&HAA6B2B&" or "&H33333C&", "&H1C&"))
            table.insert(lines, string.format(
                "{\\an5\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\b1\\bord0\\shad0\\1c&HFFFFFF&}◀",
                left_x + btn_w / 2, ry + row_h / 2, 18 * s
            ))
            add_hitbox(dec_id, left_x, btn_y, left_x + btn_w, btn_y + btn_h, function()
                state.selected = i
                item.on_adjust(-1)
                render_panel()
            end, wheel_cb)

            -- Right ▶ button
            local inc_hover = (state.hover_id == inc_id)
            table.insert(lines, rect_ass(right_x, btn_y, btn_w, btn_h, inc_hover and "&HAA6B2B&" or "&H33333C&", "&H1C&"))
            table.insert(lines, string.format(
                "{\\an5\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\b1\\bord0\\shad0\\1c&HFFFFFF&}▶",
                right_x + btn_w / 2, ry + row_h / 2, 18 * s
            ))
            add_hitbox(inc_id, right_x, btn_y, right_x + btn_w, btn_y + btn_h, function()
                state.selected = i
                item.on_adjust(1)
                render_panel()
            end, wheel_cb)

            -- Middle value area (styled as a clear clickable input box when on_enter is supported)
            local mid_x1 = left_x + btn_w + 6 * s
            local mid_x2 = right_x - 6 * s
            local mid_cx = (mid_x1 + mid_x2) / 2
            local val_hover = (state.hover_id == val_id)
            if item.on_enter then
                local vbg = val_hover and "&H3E3E4C&" or "&H24242C&"
                local vbord = val_hover and "&HAA6B2B&" or "&H444450&"
                table.insert(lines, rect_ass(mid_x1, btn_y, mid_x2 - mid_x1, btn_h, vbg, "&H14&", vbord, "&H25&", 1.0 * s))
            end

            local val_prefix = ""
            if item.swatch_hex then
                val_prefix = string.format("{\\1c%s}■ {\\1c&H90E8FF&}", hex_to_ass_bgr(item.swatch_hex))
            end
            table.insert(lines, string.format(
                "{\\an5\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\bord0\\shad0\\1c&H90E8FF&}%s%s",
                mid_cx, ry + row_h / 2, 20 * s, val_prefix, ass_escape(item.value)
            ))
            add_hitbox(val_id, mid_x1, btn_y, mid_x2, btn_y + btn_h, function()
                state.selected = i
                if item.on_enter then
                    item.on_enter()
                elseif item.on_adjust then
                    item.on_adjust(1)
                    render_panel()
                end
            end, wheel_cb)
        else
            -- Action row (entire row clickable)
            table.insert(lines, string.format(
                "{\\an6\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\bord0\\shad0\\1c&H90E8FF&}%s",
                x0 + panel_w - pad - 4 * s, ry + row_h / 2, 20 * s, ass_escape(item.value)
            ))
            add_hitbox(row_id, x0 + 12 * s, ry + 3 * s, x0 + panel_w - 12 * s, ry + row_h - 3 * s, function()
                state.selected = i
                if item.on_enter then
                    item.on_enter()
                end
                render_panel()
            end, nil)
        end
    end

    -- Footer hint
    local fy = rows_y0 + (#items * row_h) + 10 * s
    table.insert(lines, string.format(
        "{\\an7\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\bord0\\shad0\\1c&H9898A2&}点击中间框可直接输入数值   ◀▶/滚轮微调   点面板外或 Esc 关闭   设置自动保存",
        x0 + pad, fy, 16 * s
    ))

    -- Floating dropdown list rendered on top of everything
    if dropdown_overlay then
        local dd = dropdown_overlay
        local choices = dd.item.choices or {}
        local total_c = #choices
        local max_vis = math.min(7, total_c)
        local opt_h = 42 * s
        local max_scroll = math.max(0, total_c - max_vis)
        if state.dropdown_scroll > max_scroll then state.dropdown_scroll = max_scroll end
        if state.dropdown_scroll < 0 then state.dropdown_scroll = 0 end

        local list_h = max_vis * opt_h + 10 * s
        local list_y = dd.y
        if list_y + list_h > osd_h - 16 * s then
            list_y = math.max(16 * s, osd_h - list_h - 16 * s)
        end

        -- Full-screen backdrop hitbox behind the dropdown so clicking anywhere outside closes just the dropdown
        add_hitbox("dd_backdrop", 0, 0, osd_w, osd_h, function()
            state.open_dropdown_key = nil
            render_panel()
        end, nil)

        local dd_wheel = function(delta)
            state.dropdown_scroll = math.max(0, math.min(max_scroll, state.dropdown_scroll - delta))
            render_panel()
        end

        -- Dropdown card background
        table.insert(lines, rect_ass(dd.x, list_y, dd.w, list_h, "&H1E1E24&", "&H08&", "&H806848&", "&H18&", 1.5 * s))
        add_hitbox("dd_box", dd.x, list_y, dd.x + dd.w, list_y + list_h, function() end, dd_wheel)

        for v = 1, max_vis do
            local c_idx = state.dropdown_scroll + v
            local c = choices[c_idx]
            if c then
                local oy = list_y + 5 * s + (v - 1) * opt_h
                local opt_id = "dd_opt_" .. tostring(c_idx)
                local is_cur = (c_idx == dd.item.selected_idx)
                local is_hov = (state.hover_id == opt_id)
                if is_hov or is_cur then
                    local obg = is_hov and "&HAA6B2B&" or "&H3A3428&"
                    table.insert(lines, rect_ass(dd.x + 4 * s, oy + 1 * s, dd.w - 8 * s, opt_h - 2 * s, obg, "&H18&"))
                end
                local fg_hex = (is_hov or is_cur) and "&HFFFFFF&" or "&HD8D8E0&"
                local prefix = is_cur and "✓ " or "   "
                if c.swatch_hex then
                    prefix = prefix .. string.format("{\\1c%s}■ {\\1c%s}", hex_to_ass_bgr(c.swatch_hex), fg_hex)
                end
                table.insert(lines, string.format(
                    "{\\an4\\pos(%.1f,%.1f)\\fnPingFang SC\\fs%.1f\\b%d\\bord0\\shad0\\1c%s}%s%s",
                    dd.x + 12 * s, oy + opt_h / 2, 18.5 * s, is_cur and 1 or 0,
                    fg_hex, prefix, ass_escape(c.label)
                ))
                add_hitbox(opt_id, dd.x + 4 * s, oy, dd.x + dd.w - 4 * s, oy + opt_h, function()
                    dd.item.on_select(c_idx, c)
                    render_panel()
                end, dd_wheel)
            end
        end

        -- Scrollbar indicator if more tracks than visible slots
        if total_c > max_vis then
            local sb_x = dd.x + dd.w - 6 * s
            local sb_y = list_y + 6 * s
            local sb_h = list_h - 12 * s
            local thumb_h = math.max(24 * s, sb_h * (max_vis / total_c))
            local thumb_y = sb_y + (sb_h - thumb_h) * (state.dropdown_scroll / max_scroll)
            table.insert(lines, rect_ass(sb_x, sb_y, 3 * s, sb_h, "&H3A3A44&", "&H50&"))
            table.insert(lines, rect_ass(sb_x, thumb_y, 3 * s, thumb_h, "&H90E8FF&", "&H20&"))
        end
    end

    overlay.data = table.concat(lines, "\n")
    overlay:update()
end

local function find_hitbox_at(mx, my)
    if not mx or not my then return nil end
    -- Search in reverse order so buttons inside the panel take priority over panel_bg
    for i = #state.hitboxes, 1, -1 do
        local hb = state.hitboxes[i]
        if mx >= hb.x1 and mx <= hb.x2 and my >= hb.y1 and my <= hb.y2 then
            return hb
        end
    end
    return nil
end

local function handle_mouse_move()
    if not state.panel_open or not state.bindings_active then return end
    local mpos = mp.get_property_native("mouse-pos")
    if not mpos then return end
    local hb = find_hitbox_at(mpos.x, mpos.y)
    local new_hover = hb and hb.id or nil
    if new_hover ~= state.hover_id then
        state.hover_id = new_hover
        render_panel()
    end
end

local function handle_mouse_click()
    if not state.panel_open or not state.bindings_active then return end
    local mpos = mp.get_property_native("mouse-pos")
    if not mpos then return end
    local hb = find_hitbox_at(mpos.x, mpos.y)
    if not hb then
        -- Clicked outside panel -> close it
        close_panel()
        return
    end
    if hb.on_click then
        hb.on_click()
    end
end

local function handle_mouse_wheel(delta)
    if not state.panel_open or not state.bindings_active then return end
    local mpos = mp.get_property_native("mouse-pos")
    if not mpos then return end
    local hb = find_hitbox_at(mpos.x, mpos.y)
    if hb and hb.on_wheel then
        hb.on_wheel(delta)
    end
end

local PANEL_KEYS = {
    { "MBTN_LEFT", "bsub_click", handle_mouse_click, false },
    { "WHEEL_UP", "bsub_wup", function() handle_mouse_wheel(1) end, true },
    { "WHEEL_DOWN", "bsub_wdown", function() handle_mouse_wheel(-1) end, true },
    { "TAB", "bsub_tab", function()
        state.active_tab = (state.active_tab % #TABS) + 1
        state.selected = 1
        state.open_dropdown_key = nil
        render_panel()
    end, false },
    { "1", "bsub_t1", function() state.active_tab = 1; state.selected = 1; state.open_dropdown_key = nil; render_panel() end, false },
    { "2", "bsub_t2", function() state.active_tab = 2; state.selected = 1; state.open_dropdown_key = nil; render_panel() end, false },
    { "3", "bsub_t3", function() state.active_tab = 3; state.selected = 1; state.open_dropdown_key = nil; render_panel() end, false },
    { "UP", "bsub_up", function()
        local n = #get_tab_items(state.active_tab)
        state.selected = ((state.selected - 2) % n) + 1
        render_panel()
    end, true },
    { "DOWN", "bsub_down", function()
        local n = #get_tab_items(state.active_tab)
        state.selected = (state.selected % n) + 1
        render_panel()
    end, true },
    { "LEFT", "bsub_left", function()
        local item = get_tab_items(state.active_tab)[state.selected]
        if item and item.on_adjust then
            item.on_adjust(-1)
            render_panel()
        end
    end, true },
    { "RIGHT", "bsub_right", function()
        local item = get_tab_items(state.active_tab)[state.selected]
        if item and item.on_adjust then
            item.on_adjust(1)
            render_panel()
        end
    end, true },
    { "ENTER", "bsub_enter", function()
        local item = get_tab_items(state.active_tab)[state.selected]
        if item then
            if item.kind == "dropdown" then
                if state.open_dropdown_key == item.dd_key then
                    state.open_dropdown_key = nil
                else
                    state.open_dropdown_key = item.dd_key
                    local max_vis = 7
                    local total_c = #(item.choices or {})
                    local max_scroll = math.max(0, total_c - max_vis)
                    state.dropdown_scroll = math.max(0, math.min(max_scroll, (item.selected_idx or 1) - 3))
                end
                render_panel()
            elseif item.kind == "toggle" then
                item.on_toggle()
                render_panel()
            elseif item.on_enter then
                item.on_enter()
            elseif item.on_adjust then
                item.on_adjust(1)
                render_panel()
            end
        end
    end, false },
    { "ESC", "bsub_esc", function()
        if state.open_dropdown_key ~= nil then
            state.open_dropdown_key = nil
            render_panel()
        else
            close_panel()
        end
    end, false },
}

resume_panel_bindings = function()
    if state.bindings_active then return end
    state.bindings_active = true
    for _, k in ipairs(PANEL_KEYS) do
        mp.add_forced_key_binding(k[1], k[2], k[3], { repeatable = k[4] })
    end
    mp.observe_property("mouse-pos", "native", handle_mouse_move)
    mp.observe_property("osd-dimensions", "native", render_panel)
end

suspend_panel_bindings = function()
    if not state.bindings_active then return end
    state.bindings_active = false
    for _, k in ipairs(PANEL_KEYS) do
        mp.remove_key_binding(k[2])
    end
    mp.unobserve_property(handle_mouse_move)
    mp.unobserve_property(render_panel)
end

close_panel = function()
    if not state.panel_open then return end
    state.panel_open = false
    state.open_dropdown_key = nil
    state.hover_id = nil
    suspend_panel_bindings()
    overlay:remove()
end

local function toggle_panel()
    if state.panel_open then
        close_panel()
    else
        state.panel_open = true
        resume_panel_bindings()
        render_panel()
    end
end

mp.add_key_binding("Ctrl+b", "bsub-toggle-panel", toggle_panel)
mp.add_key_binding("Ctrl+t", "bsub-start-translate", start_translation)

mp.register_event("file-loaded", function()
    state.source_choice_idx = 1
    state.user_context = ""
    state.status_text = "就绪"
    -- Auto-load cached bilingual subtitle with latest saved styles if cache already exists
    local src, trk, out_ass, cache_f, status_f = resolve_target_paths()
    if src and cache_f and file_exists(cache_f) then
        state.current_source = src
        state.current_en_track = trk
        state.current_out_ass = out_ass
        state.current_cache = cache_f
        state.current_status_file = status_f
        state.status_text = "✓ 已加载缓存字幕"
        run_style_rerender_now()
    end
end)

mp.register_event("end-file", function()
    stop_translation(true)
    state.current_source = nil
    state.current_out_ass = nil
    state.status_text = "就绪"
    if state.panel_open then render_panel() end
end)

mp.register_event("shutdown", function()
    stop_translation(true)
end)
