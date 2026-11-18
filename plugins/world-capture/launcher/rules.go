package main

// 后台轮的纯规则：0.1.6 的 round.jq。排批、拼提示词、解析两种 CLI 的输出、核对判断、拼送出骨架和运行回执。
// 文件读写、加锁、起 CLI 在 round.go。jq 在哪里会报错，这里就在哪里 raise（见 jq.go），调用方按 capture.sh 的那条路走。

import (
	"regexp"
	"strconv"
	"strings"
)

const claudePrefix = "mcp__plugin_world_world__"

var roundTools = map[string][]string{
	"judge":  {"world_app_sources_read", "world_app_sources_targets"},
	"send":   {"world_app_sources_ingest", "world_app_sources_imports"},
	"report": {"world_app_sources_report_run"},
}

// 一轮最多 5 批、每批 100 条；每条原文最多交 8000 字，一批原文合计最多 60000 字。读回导入每页 10 条、最多 20 页。回执的积压清单列最早的 20 条。
const (
	limitBatches     = 5
	limitBatch       = 100
	limitItemChars   = 8000
	limitBatchChars  = 60000
	limitIncrement   = 50
	limitIncrements  = 5
	limitReadPages   = 20
	limitReadPage    = 10
	limitPendingList = 20
)

var itemFields = []string{"classification", "target_ref", "field_key", "value", "quote", "occurred_at", "links", "source_event_ref", "constraint"}

// deliveredSet：delivered/<格式>.jsonl 里每一行读得出的对象的名字。
func deliveredSet(raw string) set {
	out := set{}
	for _, line := range jqSplit(raw, "\n") {
		v, ok := fromJSON(line)
		if ok && v.k == kObject {
			out[nameOf(v)] = true
		}
	}
	return out
}

// clipped：原文太长时留头 6000 字、尾 2000 字，中间换成 round-prompt.md 里 omitted 那一句。
func clipped(e Value, omitted string) Value {
	t := get(e, "text")
	n := length(t)
	if n <= limitItemChars {
		return e
	}
	s := str(t)
	text := runeSlice(s, 0, intp(6000)) + "\n" + fill(omitted, "n", strconv.Itoa(n-8000)) + "\n" + runeSlice(s, -2000, nil)
	return e.With("text", Str(text)).With("truncated", Int(int64(n)))
}

type plan struct {
	backlog  int
	pending  []Value
	settle   []Value
	judge    [][]Value
	send     [][]Value
	readback []Value
	stale    []string
}

type namedValue struct {
	name  string
	value Value
}

// planRound：这一轮要做的事。queue 是队列文件读出来的值，results 是 results/ 里这种格式的各文件，deliveredRaw 是 delivered/<格式>.jsonl。
func planRound(queue []Value, results []namedValue, deliveredRaw, omitted string) plan {
	done := deliveredSet(deliveredRaw)
	stored := map[string]Value{}
	var storedNames []string
	for _, r := range results {
		if _, ok := stored[r.name]; !ok {
			storedNames = append(storedNames, r.name)
		}
		stored[r.name] = r.value
	}
	isItem := func(v Value) bool { return v.k == kObject && get(v, "item_id").k == kString }
	var open []Value
	for _, q := range queue {
		if !isItem(q) {
			continue
		}
		name := nameOf(q)
		if done[name] {
			continue
		}
		open = append(open, q.With("name", Str(name)))
	}
	open = uniqueBy(open, func(v Value) Value { return get(v, "name") })
	open = sortBy(open, func(v Value) Value { return Arr(get(v, "first_seen_at"), get(v, "reported_at"), get(v, "item_id")) })
	isOpen := set{}
	for _, e := range open {
		isOpen[get(e, "name").s] = true
	}
	p := plan{backlog: len(open)}
	for _, e := range open {
		p.pending = append(p.pending, Obj("item_id", get(e, "item_id"), "item_version", get(e, "item_version")))
	}
	pick := func(e Value, keys ...string) Value {
		out := Obj()
		for _, k := range keys {
			out = out.With(k, get(e, k))
		}
		return out
	}
	var judge, send []Value
	for _, e := range open {
		s, has := stored[get(e, "name").s]
		if !has {
			s = Null
		}
		_, hasResult := s.Lookup("result")
		if s.k != kNull && s.k != kObject {
			raise("has on non-object")
		}
		switch {
		case !s.IsNull() && hasResult && get(s, "result").IsNull():
			p.settle = append(p.settle, Obj("name", get(e, "name"), "item_id", get(e, "item_id"), "item_version", get(e, "item_version"),
				"dropped", get(s, "dropped")))
		case s.IsNull() || !hasResult:
			row := pick(e, "name", "item_id", "item_version", "role", "reported_at", "text")
			if get(s, "rejected").Truthy() {
				row = row.Merge(Obj("rejected", get(at(get(s, "rejected"), -1), "code"), "attempt", alt(get(s, "attempt"), Int(1))))
			}
			judge = append(judge, clipped(row, omitted))
		}
		if !s.IsNull() && hasResult && !get(s, "result").IsNull() && !get(s, "conflict").Truthy() {
			send = append(send, pick(e, "name", "item_id", "item_version", "locator", "reported_at").With("result", get(s, "result")).With("stored", s))
		}
		if get(s, "conflict").Truthy() {
			p.readback = append(p.readback, pick(e, "name", "item_id", "item_version").With("stored", s))
		}
	}
	var current []Value
	chars := 0
	for _, e := range judge {
		n := length(get(e, "text"))
		switch {
		case len(p.judge) >= limitBatches:
		case len(current) > 0 && (len(current) >= limitBatch || chars+n > limitBatchChars):
			p.judge = append(p.judge, current)
			current, chars = []Value{e}, n
		default:
			current = append(current, e)
			chars += n
		}
	}
	if len(current) > 0 {
		p.judge = append(p.judge, current)
	}
	if len(p.judge) > limitBatches {
		p.judge = p.judge[:limitBatches]
	}
	if len(send) > limitIncrement*limitIncrements {
		send = send[:limitIncrement*limitIncrements]
	}
	for i := 0; i < len(send); i += limitIncrement {
		p.send = append(p.send, send[i:min(i+limitIncrement, len(send))])
	}
	var stale []string
	for _, name := range uniqueStrings(storedNames) {
		if !isOpen[name] {
			stale = append(stale, name)
		}
	}
	for _, q := range queue {
		if isItem(q) && done[nameOf(q)] {
			stale = append(stale, nameOf(q))
		}
	}
	p.stale = uniqueStrings(stale)
	return p
}

// ---------- 落盘 ----------

type write struct {
	name    string
	replace bool
	value   Value
}

type effects struct {
	deliver []string
	remove  []string
	write   []write
}

func deliveredLine(row Value, status, round, at string, extra Value) string {
	return Obj("item_id", get(row, "item_id"), "item_version", get(row, "item_version"), "import_id", alt(get(extra, "import_id"), Null),
		"status", Str(status), "round_id", Str(round), "at", Str(at)).Merge(extra.Without("import_id")).JSON()
}

func settleEffects(p plan, round, at string) effects {
	var e effects
	for _, s := range p.settle {
		status, extra := "null", Obj()
		if get(s, "dropped").Truthy() {
			status, extra = "dropped", Obj("code", get(s, "dropped"))
		}
		e.deliver = append(e.deliver, deliveredLine(s, status, round, at, extra))
		e.remove = append(e.remove, get(s, "name").s)
	}
	e.remove = append(e.remove, p.stale...)
	return e
}

type judgeOutcome struct {
	failure    Value
	accepted   []Value
	invalid    []Value
	mismatches []Value
	unanswered []string
}

func judgeEffects(o judgeOutcome, format, round, at string) effects {
	var e effects
	for _, a := range o.accepted {
		e.write = append(e.write, write{name: get(a, "name").s, replace: get(a, "attempt").Truthy(), value: Obj("format", Str(format),
			"item_id", get(a, "item_id"), "item_version", get(a, "item_version"), "result", get(a, "result"),
			"attempt", add(alt(get(a, "attempt"), Int(0)), Int(1)), "round_id", Str(round), "judged_at", Str(at))})
	}
	for _, x := range o.invalid {
		n := add(alt(get(x, "attempt"), Int(0)), Int(1))
		var value Value
		if compare(n, Int(2)) >= 0 {
			value = Obj("format", Str(format), "item_id", get(x, "item_id"), "item_version", get(x, "item_version"), "result", Null,
				"dropped", Str("invalid_increment"), "attempt", n, "round_id", Str(round), "judged_at", Str(at))
		} else {
			value = Obj("format", Str(format), "item_id", get(x, "item_id"), "item_version", get(x, "item_version"),
				"rejected", Arr(Obj("code", Str("invalid_increment"), "round_id", Str(round))), "attempt", n)
		}
		e.write = append(e.write, write{name: get(x, "name").s, replace: get(x, "attempt").Truthy(), value: value})
	}
	return e
}

type incrementOutcome struct {
	index    int
	items    []string
	sent     bool
	exact    bool
	imports  []Value // {name, import_id, status}
	err      Value
	rejected []Value // {name, code}
}

type sendOutcome struct {
	increments []incrementOutcome
	complete   bool
	found      Value // 对象：名字 → import_id
	unknown    [][]string
}

func sendEffects(p plan, o *sendOutcome, round, at string) effects {
	rows := map[string]Value{}
	for _, group := range p.send {
		for _, r := range group {
			rows[get(r, "name").s] = r
		}
	}
	type outcome struct {
		kind     string
		row      Value
		importID Value
		mismatch bool
		code     Value
	}
	var all []outcome
	if o != nil {
		for _, inc := range o.increments {
			got := map[string]Value{}
			for _, imp := range inc.imports {
				got[get(imp, "name").s] = get(imp, "import_id")
			}
			why := map[string]Value{}
			for _, r := range inc.rejected {
				why[get(r, "name").s] = get(r, "code")
			}
			for _, name := range inc.items {
				row, ok := rows[name]
				if !ok {
					continue
				}
				switch {
				case got[name].Truthy():
					all = append(all, outcome{kind: "imported", row: row, importID: got[name], mismatch: !inc.exact})
				case why[name].Truthy():
					all = append(all, outcome{kind: "rejected", row: row, code: why[name]})
				case equal(inc.err, Str("IDEMPOTENCY_CONFLICT")):
					all = append(all, outcome{kind: "conflict", row: row})
				}
			}
		}
	}
	found, complete := Obj(), false
	if o != nil {
		found, complete = o.found, o.complete
	}
	for _, row := range p.readback {
		id := get(found, get(row, "name").s)
		if id.Truthy() {
			all = append(all, outcome{kind: "read_back", row: row, importID: id})
		} else if complete {
			all = append(all, outcome{kind: "unflag", row: row})
		}
	}
	attempt := func(row Value) Value { return alt(path(row, "stored", "attempt"), Int(1)) }
	var e effects
	status := map[string]string{"imported": "imported", "read_back": "conflict", "rejected": "dropped"}
	for _, x := range all {
		if x.kind == "imported" || x.kind == "read_back" || (x.kind == "rejected" && compare(attempt(x.row), Int(2)) >= 0) {
			extra := Obj("import_id", x.importID)
			if x.mismatch {
				extra = extra.With("copy_mismatch", True)
			}
			if x.code.Truthy() {
				extra = extra.With("code", x.code)
			}
			e.deliver = append(e.deliver, deliveredLine(x.row, status[x.kind], round, at, extra))
			e.remove = append(e.remove, get(x.row, "name").s)
		}
	}
	for _, x := range all {
		stored := get(x.row, "stored")
		var value Value
		switch {
		case x.kind == "rejected" && compare(attempt(x.row), Int(2)) < 0:
			value = Obj("format", get(stored, "format"), "item_id", get(x.row, "item_id"), "item_version", get(x.row, "item_version"),
				"rejected", add(alt(get(stored, "rejected"), Arr()), Arr(Obj("code", x.code, "round_id", Str(round)))), "attempt", attempt(x.row))
		case x.kind == "conflict":
			value = stored.Merge(Obj("conflict", Str(round)))
		case x.kind == "unflag":
			value = stored.Without("conflict")
		default:
			continue
		}
		e.write = append(e.write, write{name: get(x.row, "name").s, replace: true, value: value})
	}
	return e
}

// ---------- 提示词 ----------

// promptSection：round-prompt.md 里 <!-- kind --> 之后、下一个标记之前的一段，去掉两头的空白。
func promptSection(text, kind string) string {
	parts := jqSplit(text, "<!-- "+kind+" -->")
	section := ""
	if len(parts) > 1 {
		section = parts[1]
	}
	pieces := jqSplit(section, "\n<!-- ")
	if len(pieces) == 0 {
		raise("section missing")
	}
	return trimRightJQ(trimLeftJQ(pieces[0]))
}

// skillRules：world-source-extract 技能里 rules-from 那一段列出的各节，按技能里的顺序原样交给判断轮；少一节或多一节交 false。
func skillRules(skill, names string) (string, bool) {
	var wanted []string
	for _, n := range jqSplit(names, "\n") {
		if n != "" {
			wanted = append(wanted, n)
		}
	}
	var kept []string
	for _, part := range jqSplit(skill, "\n## ") {
		for _, n := range wanted {
			if strings.HasPrefix(part, n+"\n") {
				kept = append(kept, "## "+part)
				break
			}
		}
	}
	if len(kept) != len(wanted) {
		return "", false
	}
	return trimRightJQ(strings.Join(kept, "\n")), true
}

func codeBlock(v Value) string { return "```json\n" + v.JSON() + "\n```" }

func since(batch []Value) string {
	var times []Value
	for _, e := range batch {
		t, ok := fromDate(first19(str(get(e, "reported_at"))) + "Z")
		if !ok {
			raise("date")
		}
		times = append(times, Int(t))
	}
	return toDate(minOf(times).f - 86400)
}

// judgePrompt：批内每条用短编号 key（"1" 起）代替 item_id、item_version。
func judgePrompt(template, rules string, cfg Value, batch []Value) string {
	items := make([]Value, len(batch))
	for i, e := range batch {
		items[i] = Obj("key", Str(strconv.Itoa(i+1))).Merge(e.Without("name", "attempt", "item_id", "item_version"))
	}
	body := Obj("selection_id", get(cfg, "selection_id"), "selection_version", get(cfg, "selection_version"), "since", Str(since(batch)),
		"items", ArrOf(items))
	return fill(template, "rules", rules, "batch", codeBlock(body)) + "\n"
}

func sendPrompt(template, readbackStep, ingestStep string, cfg Value, increments []Value, readback []Value) string {
	var steps []string
	if len(readback) > 0 {
		steps = append(steps, fill(readbackStep, "pages", strconv.Itoa(limitReadPages),
			"args", codeBlock(Obj("selection_id", get(cfg, "selection_id"), "limit", Int(limitReadPage)))))
	}
	for _, inc := range increments {
		steps = append(steps, fill(ingestStep, "args", codeBlock(inc)))
	}
	numbered := make([]string, len(steps))
	for i, s := range steps {
		numbered[i] = strconv.Itoa(i+1) + ". " + s
	}
	return fill(template, "steps", strings.Join(numbered, "\n\n")) + "\n"
}

func reportPrompt(template string, args Value) string {
	return fill(template, "args", codeBlock(args)) + "\n"
}

// ---------- 两种 CLI 的输出 ----------

type toolCall struct {
	tool   Value
	args   Value
	text   Value
	failed bool
}

type cliResult struct {
	events     int
	mcp        Value
	calls      []toolCall
	denied     []Value
	final      Value
	errors     []string
	apiStatus  Value
	worldTools Value // 数组或 null
	requests   Value
	usage      Value
	failure    Value
}

func body(v Value) Value {
	if v.k != kString {
		return Null
	}
	if x, ok := fromJSON(v.s); ok {
		return x
	}
	return Null
}

func firstText(v Value) Value {
	switch v.k {
	case kString:
		return v
	case kArray:
		for _, x := range v.arr {
			if x.k == kObject && equal(get(x, "type"), Str("text")) {
				return get(x, "text")
			}
		}
	}
	return Null
}

func fullContent(v Value) Value {
	if v.k != kObject {
		return v
	}
	if sc := get(v, "structuredContent"); sc.k == kObject {
		return Str(sc.JSON())
	}
	return get(v, "content")
}

func is(v Value, s string) bool { return equal(v, Str(s)) }

func ltrimstr(v Value, prefix string) Value {
	if v.k == kString && strings.HasPrefix(v.s, prefix) {
		return Str(v.s[len(prefix):])
	}
	return v
}

// parseClaude：claude -p --output-format stream-json --verbose 的每一行。
func parseClaude(rows []Value) cliResult {
	for _, r := range rows {
		if r.k != kObject {
			raise("row")
		}
	}
	init, result := Null, Null
	initSeen := false
	for _, r := range rows {
		if !initSeen && is(get(r, "type"), "system") && is(get(r, "subtype"), "init") {
			init, initSeen = r, true
		}
		if is(get(r, "type"), "result") {
			result = r
		}
	}
	outs := Obj()
	for _, r := range rows {
		if !is(get(r, "type"), "user") {
			continue
		}
		full := get(r, "tool_use_result")
		var blocks []Value
		for _, b := range eachOpt(path(r, "message", "content")) {
			if b.k == kObject && is(get(b, "type"), "tool_result") {
				blocks = append(blocks, b)
			}
		}
		if len(blocks) == 1 && !fullContent(full).IsNull() {
			blocks = []Value{blocks[0].Merge(Obj("content", fullContent(full)))}
		}
		for _, b := range blocks {
			outs = outs.Merge(Obj(tostring(get(b, "tool_use_id")), b))
		}
	}
	out := cliResult{events: len(rows), mcp: Null, apiStatus: get(result, "api_error_status"), worldTools: Null, requests: Null, usage: Null}
	if initSeen {
		servers := alt(get(init, "mcp_servers"), Arr())
		world, found := Null, false
		for _, s := range each(servers) {
			if is(get(s, "name"), "plugin:world:world") && !found {
				world, found = s, true
			}
		}
		out.mcp = alt(get(world, "status"), Str("missing"))
	}
	var ids []string
	for _, r := range rows {
		if !is(get(r, "type"), "assistant") {
			continue
		}
		if id := path(r, "message", "id"); id.k == kString {
			ids = append(ids, id.s)
		}
		for _, b := range eachOpt(path(r, "message", "content")) {
			if b.k != kObject || !is(get(b, "type"), "tool_use") {
				continue
			}
			if !startsWith(get(b, "name"), claudePrefix) {
				continue
			}
			o := get(outs, tostring(get(b, "id")))
			out.calls = append(out.calls, toolCall{tool: ltrimstr(get(b, "name"), claudePrefix), args: get(b, "input"),
				text: firstText(get(o, "content")), failed: o.IsNull() || equal(get(o, "is_error"), True)})
		}
	}
	for _, d := range each(alt(get(result, "permission_denials"), Arr())) {
		out.denied = append(out.denied, get(d, "tool_name"))
	}
	if r := get(result, "result"); r.k == kString {
		out.final = r
	} else {
		out.final = Null
	}
	if equal(get(result, "is_error"), True) {
		out.errors = append(out.errors, tostring(alt(get(result, "result"), Str("error"))))
	}
	if initSeen {
		var tools []Value
		for _, t := range each(alt(get(init, "tools"), Arr())) {
			if t.k == kString && strings.HasPrefix(t.s, claudePrefix) {
				tools = append(tools, ltrimstr(t, claudePrefix))
			}
		}
		out.worldTools = ArrOf(tools)
	}
	if n := len(uniqueStrings(ids)); n > 0 {
		out.requests = Int(int64(n))
	}
	if u := get(result, "usage"); u.k == kObject {
		out.usage = Obj("input_tokens", add(add(alt(get(u, "input_tokens"), Int(0)), alt(get(u, "cache_creation_input_tokens"), Int(0))),
			alt(get(u, "cache_read_input_tokens"), Int(0))),
			"cached_input_tokens", alt(get(u, "cache_read_input_tokens"), Int(0)), "output_tokens", alt(get(u, "output_tokens"), Int(0)))
	}
	return out
}

// parseCodex：codex exec --json 的每一行。
func parseCodex(rows []Value) cliResult {
	for _, r := range rows {
		if r.k != kObject {
			raise("row")
		}
	}
	out := cliResult{events: len(rows), mcp: Null, final: Null, apiStatus: Null, worldTools: Null, requests: Null, usage: Null}
	completed := func(r Value, itemType string) bool {
		return is(get(r, "type"), "item.completed") && is(path(r, "item", "type"), itemType)
	}
	var errs []Value
	for _, r := range rows {
		if completed(r, "mcp_tool_call") && is(path(r, "item", "server"), "world") {
			item := get(r, "item")
			out.calls = append(out.calls, toolCall{tool: get(item, "tool"), args: get(item, "arguments"), text: firstText(path(item, "result", "content")),
				failed: !is(get(item, "status"), "completed") || !get(item, "error").IsNull()})
		}
		if completed(r, "agent_message") {
			out.final = path(r, "item", "text")
		}
	}
	for _, r := range rows {
		if is(get(r, "type"), "error") {
			errs = append(errs, get(r, "message"))
		}
	}
	for _, r := range rows {
		if is(get(r, "type"), "turn.failed") {
			errs = append(errs, path(r, "error", "message"))
		}
	}
	for _, r := range rows {
		if completed(r, "error") {
			errs = append(errs, path(r, "item", "message"))
		}
	}
	for _, e := range errs {
		out.errors = append(out.errors, tostring(e))
	}
	var usages []Value
	for _, r := range rows {
		if is(get(r, "type"), "turn.completed") {
			usages = append(usages, get(r, "usage"))
		}
	}
	if len(usages) > 0 {
		column := func(key string) Value {
			values := make([]Value, len(usages))
			for i, u := range usages {
				values[i] = alt(get(u, key), Int(0))
			}
			return sum(values)
		}
		out.usage = Obj("input_tokens", column("input_tokens"), "cached_input_tokens", column("cached_input_tokens"), "output_tokens", column("output_tokens"))
	}
	return out
}

var (
	mcpFailed    = regexp.MustCompile(`required MCP servers failed to initialize`)
	mcpNetwork   = regexp.MustCompile(`error sending request|dns error|[Cc]onnection refused|timed out|[Nn]etwork`)
	loginPattern = regexp.MustCompile(`401 Unauthorized|403 Forbidden|[Ii]nvalid API key|/login|[Nn]ot logged in|log in again|refresh token|suspended|authentication_error`)
	netPattern   = regexp.MustCompile(`error sending request|stream disconnected|[Cc]onnection refused|ECONNREFUSED|ENOTFOUND|ETIMEDOUT|EAI_AGAIN|Unable to connect|fetch failed|getaddrinfo`)
)

func failure(class, detail string) Value { return Obj("class", Str(class), "detail", Str(detail)) }

// classify：失败分五类（ADR 决定九）。stderr 是标准错误的末尾一段。
func classify(r cliResult, agent string, status int, timedOut bool, stderr string) Value {
	text := strings.Join(r.errors, "\n") + "\n" + stderr
	switch {
	case timedOut:
		return failure("other", "timeout")
	case status == 126 || status == 127:
		return failure("program_missing", "exit "+strconv.Itoa(status))
	case agent == "claude" && (equal(r.apiStatus, Int(401)) || equal(r.apiStatus, Int(403))):
		return failure("login_invalid", "api "+tostring(r.apiStatus))
	case mcpFailed.MatchString(text):
		if mcpNetwork.MatchString(text) {
			return failure("network", "world")
		}
		return failure("world_unavailable", "mcp_not_ready")
	case loginPattern.MatchString(text):
		return failure("login_invalid", "auth")
	case netPattern.MatchString(text):
		return failure("network", "model")
	case r.events == 0:
		return failure("other", "output_unreadable")
	case agent == "claude" && !is(r.mcp, "connected"):
		return failure("world_unavailable", "mcp_"+tostring(r.mcp))
	case status != 0:
		return failure("other", "exit "+strconv.Itoa(status))
	}
	return Null
}

// ---------- 判断轮的结果 ----------

func boundedText(v Value, lo, hi int) bool {
	if v.k != kString {
		return false
	}
	n := length(v)
	return n >= lo && n <= hi
}

// jq 的 $ 也匹配末尾一个换行之前，所以这些式子末尾都允许一个 \n。
var (
	targetRefPattern  = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}@[1-9][0-9]*\n?$`)
	occurredPattern   = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?(Z|[+-][0-9]{2}:[0-9]{2})\n?$`)
	eventRefPattern   = regexp.MustCompile(`^event:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\n?$`)
	toolNamePattern   = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}\n?$`)
	versionDirPattern = regexp.MustCompile(`^[0-9]+\.[0-9]+\.[0-9]+\n?$`)
)

func oneOf(v Value, options ...string) bool {
	for _, o := range options {
		if is(v, o) {
			return true
		}
	}
	return false
}

func validItem(r Value) bool {
	if r.k != kObject {
		return false
	}
	for _, k := range r.Keys() {
		if !contains(itemFields, k) {
			return false
		}
	}
	matches := func(v Value, re *regexp.Regexp) bool { return v.k == kString && re.MatchString(v.s) }
	value := get(r, "value")
	valueOK := value.IsNull() || boundedText(value, 0, 4000)
	if !valueOK && value.k == kArray && len(value.arr) <= 50 {
		valueOK = true
		for _, x := range value.arr {
			if !boundedText(x, 0, 2048) {
				valueOK = false
			}
		}
	}
	links := get(r, "links")
	linksOK := links.IsNull()
	if links.k == kArray && len(links.arr) <= 20 {
		linksOK = true
		for _, x := range links.arr {
			if !boundedText(x, 1, 2048) {
				linksOK = false
			}
		}
	}
	nullOr := func(key string, ok func(Value) bool) bool { v := get(r, key); return v.IsNull() || ok(v) }
	return oneOf(get(r, "classification"), "fact", "decision", "suggestion", "question", "unknown") &&
		nullOr("target_ref", func(v Value) bool { return matches(v, targetRefPattern) }) &&
		nullOr("field_key", func(v Value) bool { return boundedText(v, 1, 300) }) &&
		valueOK &&
		nullOr("quote", func(v Value) bool { return boundedText(v, 1, 2000) }) &&
		nullOr("occurred_at", func(v Value) bool { return matches(v, occurredPattern) }) &&
		linksOK &&
		nullOr("source_event_ref", func(v Value) bool { return matches(v, eventRefPattern) }) &&
		nullOr("constraint", func(v Value) bool { return oneOf(v, "none", "upstream_blocked", "pending_contract_unverified") })
}

func toolBody(r cliResult, tool string) Value {
	last := Null
	for _, c := range r.calls {
		if is(c.tool, tool) && !c.failed {
			last = body(c.text)
		}
	}
	return last
}

func toolError(r cliResult, tool string) Value {
	last := Null
	for _, c := range r.calls {
		if !is(c.tool, tool) {
			continue
		}
		code := alt(path(body(c.text), "error", "code"), Null)
		if code.IsNull() && c.failed {
			code = Str("tool_failed")
		}
		if code.Truthy() {
			last = code
		}
	}
	return last
}

// answer：最终答复里第一个 { 到最后一个 } 那一段的 JSON。
func answer(r cliResult) Value {
	final := alt(r.final, Str(""))
	s := str(final)
	i, j := strings.IndexByte(s, '{'), strings.LastIndexByte(s, '}')
	if i < 0 || j < i {
		return Null
	}
	if v, ok := fromJSON(s[i : j+1]); ok {
		return v
	}
	return Null
}

func answerKey(r Value) Value {
	if r.k != kObject {
		return Null
	}
	switch k := get(r, "key"); k.k {
	case kString:
		return k
	case kNumber:
		return Str(tostring(k))
	}
	return Null
}

// judgeOutcomeOf：只认这一次调用里真的读到了生效的选择和非空的目标。
func judgeOutcomeOf(r cliResult, batch []Value, cfg Value) judgeOutcome {
	by := map[string]Value{}
	for i, e := range batch {
		by[strconv.Itoa(i+1)] = e
	}
	selection := get(toolBody(r, "world_app_sources_read"), "selection")
	targets := get(toolBody(r, "world_app_sources_targets"), "targets")
	errCode := alt(toolError(r, "world_app_sources_read"), toolError(r, "world_app_sources_targets"))
	switch {
	case selection.IsNull() || targets.k != kArray:
		class := "world_unavailable"
		if is(errCode, "HTTP_UNAVAILABLE") {
			class = "network"
		}
		return judgeOutcome{failure: Obj("class", Str(class), "detail", alt(errCode, Str("tools_not_called")))}
	case !equal(get(selection, "selection_id"), get(cfg, "selection_id")) || !is(get(selection, "status"), "active") ||
		!equal(get(selection, "version"), get(cfg, "selection_version")):
		return judgeOutcome{failure: failure("other", "selection_changed")}
	case len(targets.arr) == 0:
		return judgeOutcome{failure: failure("other", "targets_empty")}
	}
	a := answer(r)
	results := get(a, "results")
	if results.k != kArray {
		return judgeOutcome{failure: failure("other", "answer_unreadable")}
	}
	o := judgeOutcome{failure: Null}
	seen := set{}
	for _, x := range results.arr {
		key := tostring(alt(answerKey(x), Str("")))
		e, ok := by[key]
		mismatch := func(reason string) Value {
			return Obj("key", Str(key), "item_id", get(e, "item_id"), "item_version", get(e, "item_version"), "reason", Str(reason))
		}
		_, hasResult := x.Lookup("result")
		switch {
		case !ok:
			k := Null
			if x.k == kObject {
				k = get(x, "key")
			}
			o.mismatches = append(o.mismatches, Obj("key", k, "reason", Str("not_in_batch")))
		case seen[key]:
			o.mismatches = append(o.mismatches, mismatch("duplicate"))
		case !hasResult:
			o.mismatches = append(o.mismatches, mismatch("no_result"))
			seen[key] = true
		case get(x, "result").IsNull():
			o.accepted = append(o.accepted, e.Merge(Obj("result", Null)))
			seen[key] = true
		case validItem(get(x, "result")):
			kept := Obj()
			res := get(x, "result")
			for _, k := range res.Keys() {
				if v := get(res, k); !v.IsNull() {
					kept = kept.With(k, v)
				}
			}
			o.accepted = append(o.accepted, e.Merge(Obj("result", kept)))
			seen[key] = true
		default:
			o.invalid = append(o.invalid, e)
			seen[key] = true
		}
	}
	for i, e := range batch {
		if !seen[strconv.Itoa(i+1)] {
			o.unanswered = append(o.unanswered, tostring(get(e, "name")))
		}
	}
	return o
}

// ---------- 送出 ----------

func incrementsOf(groups [][]Value, cfg Value, round string) []Value {
	out := make([]Value, len(groups))
	for k, group := range groups {
		ready := Null
		var items []Value
		for _, e := range group {
			t := get(e, "reported_at")
			if ready.IsNull() || before(str(ready), str(t)) {
				ready = t
			}
			items = append(items, add(add(Obj("item_id", get(e, "item_id"), "item_version", get(e, "item_version")), get(e, "result")),
				Obj("locator", get(e, "locator"))))
		}
		out[k] = Obj("selection_id", get(cfg, "selection_id"), "selection_version", get(cfg, "selection_version"),
			"increment", Obj("format", Str("world-source-increment/0.1"), "source_id", get(cfg, "source_id"),
				"snapshot_version", Str("queue-"+round), "batch_id", Str("batch-"+round+"-"+strconv.Itoa(k+1)),
				"source_ready_at", ready, "items", ArrOf(items)))
	}
	return out
}

func sentNames(c toolCall) []string {
	var out []string
	for _, x := range eachOpt(alt(path(c.args, "increment", "items"), Arr())) {
		if x.k == kObject {
			out = append(out, nameOf(x))
		}
	}
	return out
}

func sendOutcomeOf(r cliResult, increments []Value) *sendOutcome {
	var ingests []toolCall
	for _, c := range r.calls {
		if is(c.tool, "world_app_sources_ingest") {
			ingests = append(ingests, c)
		}
	}
	all := set{}
	o := &sendOutcome{found: Obj()}
	for k, inc := range increments {
		var mine []string
		for _, it := range each(path(inc, "increment", "items")) {
			mine = append(mine, nameOf(it))
			all[nameOf(it)] = true
		}
		mineSet := set{}
		for _, n := range mine {
			mineSet[n] = true
		}
		var exact, call *toolCall
		for i := range ingests {
			if equal(ingests[i].args, inc) {
				exact = &ingests[i]
				break
			}
		}
		call = exact
		if call == nil {
			for i := range ingests {
				hit := false
				for _, n := range sentNames(ingests[i]) {
					hit = hit || mineSet[n]
				}
				if hit {
					call = &ingests[i]
					break
				}
			}
		}
		b := Null
		if call != nil {
			b = body(call.text)
		}
		res := incrementOutcome{index: k, items: mine, sent: call != nil, exact: exact != nil}
		for _, imp := range each(alt(get(b, "imports"), Arr())) {
			res.imports = append(res.imports, Obj("name", Str(tostring(get(imp, "source_item_id"))+"@"+tostring(get(imp, "source_version"))),
				"import_id", get(imp, "import_id"), "status", get(imp, "status")))
		}
		res.err = alt(path(b, "error", "code"), Null)
		if res.err.IsNull() && call != nil && b.IsNull() {
			res.err = Str("tool_failed")
		}
		for _, rej := range each(alt(path(b, "error", "rejected"), Arr())) {
			res.rejected = append(res.rejected, Obj("name", Str(nameOf(rej)), "code", get(rej, "code")))
		}
		o.increments = append(o.increments, res)
	}
	var pages []Value
	for _, c := range r.calls {
		if is(c.tool, "world_app_sources_imports") && !c.failed {
			if b := body(c.text); !b.IsNull() {
				pages = append(pages, b)
			}
		}
	}
	o.complete = len(pages) > 0 && get(pages[len(pages)-1], "next_cursor").IsNull()
	for _, page := range pages {
		for _, it := range eachOpt(get(page, "items")) {
			o.found = o.found.Merge(Obj(tostring(get(it, "source_item_id"))+"@"+tostring(get(it, "source_version")), get(it, "import_id")))
		}
	}
	for _, c := range ingests {
		names := sentNames(c)
		hit := false
		for _, n := range names {
			hit = hit || all[n]
		}
		if !hit {
			o.unknown = append(o.unknown, names)
		}
	}
	return o
}

// ---------- 运行回执 ----------

func reportArgs(cfg Value, round, started, finished string, p plan, files Value, o *sendOutcome, taken Value) Value {
	backlog := p.backlog
	planned, accepted := 0, 0
	var ids []Value
	blocked := false
	if o != nil {
		planned = len(o.increments)
		for _, inc := range o.increments {
			if inc.sent && inc.err.IsNull() {
				accepted++
			}
			if is(inc.err, "SOURCE_ITEMS_REJECTED") || is(inc.err, "IDEMPOTENCY_CONFLICT") {
				blocked = true
			}
			for _, imp := range inc.imports {
				ids = append(ids, get(imp, "import_id"))
			}
		}
	}
	coverage, code := "ready", "no_new_content"
	switch {
	case backlog > 0:
		coverage, code = "partial", "coverage_incomplete"
	case len(ids) > 0:
		code = "increment_ready"
	case compare(taken, Int(0)) > 0:
		code = "no_business_increment"
	}
	issues := Arr()
	issueCount := 0
	if backlog > 0 {
		issues, issueCount = Arr(Obj("code", Str("extraction_pending"))), 1
	}
	var pending []Value
	for i, e := range p.pending {
		if i >= limitPendingList {
			break
		}
		pending = append(pending, Obj("item_id", get(e, "item_id"), "reason", Str("extraction_pending"), "item_version", get(e, "item_version")))
	}
	delivery := "unknown"
	switch {
	case accepted == planned && backlog > 0:
		delivery = "accepted_with_gaps"
	case accepted == planned:
		delivery = "accepted"
	case blocked:
		delivery = "blocked"
	}
	importIDs := ids
	if len(importIDs) > 1000 {
		importIDs = importIDs[:1000]
	}
	return Obj("selection_id", get(cfg, "selection_id"), "request_key", Str("run-"+round), "selection_version", get(cfg, "selection_version"),
		"trigger", Str("source_change"), "observed_at", Str(started), "started_at", Str(started), "finished_at", Str(finished),
		"coverage_status", Str(coverage), "coverage_code", Str(code), "discovered_files", get(files, "count"), "read_files", get(files, "count"),
		"read_bytes", get(files, "bytes"), "issue_count", Int(int64(issueCount)), "issues", issues, "pending_count", Int(int64(backlog)),
		"pending", ArrOf(pending), "planned_batches", Int(int64(planned)), "accepted_batches", Int(int64(accepted)),
		"delivery_status", Str(delivery), "import_count", Int(int64(len(ids))), "import_ids", ArrOf(importIDs))
}

// ---------- 只给模型看这次要用的 world 工具（Claude Code） ----------

func toolNames(v Value) []string {
	if v.k != kArray {
		return nil
	}
	var out []string
	for _, x := range v.arr {
		if x.k == kString && toolNamePattern.MatchString(x.s) {
			out = append(out, x.s)
		}
	}
	return out
}

func knownTools(old, seen Value) Value {
	return strs(uniqueStrings(append(toolNames(old), toolNames(seen)...)))
}

func hiddenTools(names Value, kind string) string {
	var hidden []string
	for _, n := range toolNames(names) {
		if !contains(roundTools[kind], n) {
			hidden = append(hidden, n)
		}
	}
	hidden = uniqueStrings(hidden)
	for i := range hidden {
		hidden[i] = claudePrefix + hidden[i]
	}
	return strings.Join(hidden, ",")
}

// ---------- 配置与已装的 world 插件 ----------

// roundConfig：config.json 里这种 Agent 合用的那一项，交出后台轮要的三项。
func roundConfig(config Value, agent, format string) (Value, bool) {
	if _, _, _, ok := configEntry(config, agent, format); !ok {
		return Null, false
	}
	e := get(get(config, "agents"), agent)
	return Obj("selection_id", get(e, "selection_id"), "selection_version", get(e, "selection_version"), "source_id", get(e, "source_id")), true
}

// installedWorld：Claude Code 的 installed_plugins.json 里 world@tkos-world 当前装在哪（用户级优先，取第一个绝对路径）。
func installedWorld(data Value) string {
	entries := alt(get(get(data, "plugins"), "world@tkos-world"), Arr())
	if entries.k != kArray {
		entries = Arr()
	}
	var ordered []Value
	for _, e := range entries.arr {
		if is(get(e, "scope"), "user") {
			ordered = append(ordered, e)
		}
	}
	for _, e := range append(ordered, entries.arr...) {
		if p := get(e, "installPath"); p.k == kString && strings.HasPrefix(p.s, "/") {
			return p.s
		}
	}
	return ""
}

// newestVersion：Codex 插件缓存里 world 各版本目录名中版本号最大的（一样大时取后列出的）。
func newestVersion(names []string) string {
	var vs []Value
	for _, n := range names {
		if versionDirPattern.MatchString(n) {
			vs = append(vs, Str(n))
		}
	}
	vs = sortBy(vs, func(v Value) Value {
		var parts []Value
		for _, p := range strings.Split(v.s, ".") {
			f, _ := strconv.ParseFloat(strings.TrimSuffix(p, "\n"), 64)
			parts = append(parts, Num(f))
		}
		return ArrOf(parts)
	})
	if len(vs) == 0 {
		return ""
	}
	return vs[len(vs)-1].s
}

// ---------- 间隔 ----------

type gateResult struct {
	failures int
	next     Value
	tooSoon  bool
}

// gate：上一轮开始后至少隔 30 分钟再起；连续失败几轮，间隔就翻几倍，最长 4 小时（ADR 决定九）。
func gate(rounds []Value, now string) gateResult {
	sorted := sortBy(rounds, func(v Value) Value { return Arr(get(v, "started_at"), get(v, "round_id")) })
	failed := 0
	for i := len(sorted) - 1; i >= 0 && !get(sorted[i], "failure").IsNull(); i-- {
		failed++
	}
	gap := int64(14400)
	if failed < 4 {
		gap = min(int64(1800)<<failed, 14400)
	}
	g := gateResult{failures: failed, next: Null}
	if len(sorted) == 0 {
		return g
	}
	started := get(sorted[len(sorted)-1], "started_at")
	if started.k != kString {
		return g
	}
	t, ok := fromDate(first19(started.s) + "Z")
	if !ok {
		return g
	}
	g.next = Str(toDate(float64(t + gap)))
	n, _ := fromDate(now)
	g.tooSoon = n < t+gap
	return g
}

// ---------- results/ 与队列：一个文件一个值，读不出的只跳过它自己 ----------

func byFile(files []namedFile) []namedValue {
	var out []namedValue
	for _, f := range files {
		if v, ok := fromJSON(f.joined); ok {
			out = append(out, namedValue{f.name, v})
		}
	}
	return out
}
