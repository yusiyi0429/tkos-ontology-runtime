package main

// 起轮决定与后台轮：0.1.6 的 capture.sh 的 decide、round、run_round 及其各步（ADR 决定三、九）。
// 一轮里每次模型调用是一次单独的 claude -p 或 codex exec：判断那次只有两个只读工具，交回的判断由这里核对、落盘；
// 送出那次只有送出和读回两个工具，参数是这里算好的骨架加上已落盘的判断；最后一次只报运行回执。

import (
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// 后台轮的 world 连接：服务名 world 和地址要与 world 插件的 mcp.json 逐字一致，令牌按这两样找。
const worldURL = "https://world.example.com/app/mcp"

// 锁比一轮的硬时限再老这么多秒，就当持锁的进程已经不在了。
const lockMargin = 600

func roundLimit() int64 {
	v := os.Getenv("TKOS_CAPTURE_ROUND_LIMIT")
	if v == "" || strings.Trim(v, "0123456789") != "" {
		return 1200
	}
	n, err := strconv.ParseInt(v, 10, 64)
	if err != nil {
		return 1200
	}
	return n
}

var firstSeenPattern = regexp.MustCompile(`"first_seen_at":"[^"\n]*"`)
var firstSeenCapture = regexp.MustCompile(`"first_seen_at":"([^"]*)"`)

// entryFiles：目录（含子目录）下的 entry-*.json。
func entryFiles(dir string) []string {
	var out []string
	filepath.WalkDir(dir, func(p string, d os.DirEntry, err error) error {
		if err == nil && d.Type().IsRegular() && strings.HasPrefix(d.Name(), "entry-") && strings.HasSuffix(d.Name(), ".json") {
			out = append(out, p)
		}
		return nil
	})
	return out
}

// decide：起轮决定。队列规则（最早一条等了 30 分钟或会话结束），加上组件、间隔与锁。
func (c *capturer) decide() {
	var seen []Value
	for _, f := range entryFiles(c.queue) {
		b, err := os.ReadFile(f)
		if err != nil {
			continue
		}
		for _, line := range strings.Split(string(b), "\n") {
			for _, m := range firstSeenPattern.FindAllString(line, -1) {
				if t := firstSeenCapture.FindStringSubmatch(string(jqValidUTF8([]byte(m)))); t != nil {
					seen = append(seen, Str(t[1]))
				}
			}
		}
	}
	oldest := minOf(seen)
	reason := Null
	switch {
	case len(seen) == 0:
	case c.event == "SessionEnd":
		reason = Str("session_end")
	default:
		if oldest.k == kString {
			if since, ok := fromDate(oldest.s); ok && float64(time.Now().UnixNano())/1e9-float64(since) >= 1800 {
				reason = Str("waited")
			}
		}
	}
	decision := Obj("agent", Str(c.agent), "event", Str(c.event), "format", Str(c.format), "due", Bool(!reason.IsNull()), "reason", reason,
		"queued", Int(int64(len(seen))), "oldest_first_seen_at", oldest, "decided_at", Str(nowISO()))
	rounds := roundsOfFormat(c.home, c.format)
	lock := filepath.Join(c.home, "round.lock")
	locked := isDir(lock) && !lockStale(lock)
	capturing := false
	if dir := componentDir(); dir != "" && exists(filepath.Join(dir, "agent-channel.json")) {
		capturing = true
		c.paused("component_capturing")
	} else {
		os.Remove(filepath.Join(c.home, "paused.json"))
	}
	g := gate(rounds, nowISO())
	due := !reason.IsNull()
	blocked := Null
	switch {
	case !due:
	case capturing:
		blocked = Str("component_capturing")
	case locked:
		blocked = Str("round_running")
	case g.tooSoon:
		blocked = Str("too_soon")
	}
	run := due && !capturing && !g.tooSoon && !locked
	gated := decision.Merge(Obj("run", Bool(run), "blocked", blocked, "failures", Int(int64(g.failures)), "next_round_at", g.next))
	if file := os.Getenv("TKOS_CAPTURE_DECISION_FILE"); file != "" {
		replaceFile(file, gated.JSON()+"\n", c.work)
	}
	if run {
		c.round(reason.s)
	}
}

// paused.json：后台轮不起的原因（首次和最近一次碰到的时刻）；原因不在了，下一次钩子删掉它。
func (c *capturer) paused(reason string) {
	file := filepath.Join(c.home, "paused.json")
	seen := nowISO()
	first := firstSeenIn(file)
	if first == "" {
		first = seen
	}
	replaceFile(file, `{"reason":"`+reason+`","first_seen_at":"`+first+`","last_seen_at":"`+seen+`"}`+"\n", c.work)
}

var firstSeenSed = regexp.MustCompile(`"first_seen_at":"([0-9TZ:-]*)"`)

// firstSeenIn 是 sed -n 's/.*"first_seen_at":"\([0-9TZ:-]*\)".*/\1/p'：每一行最后一处，几行就拼几行。
func firstSeenIn(file string) string {
	b, err := os.ReadFile(file)
	if err != nil {
		return ""
	}
	var found []string
	for _, line := range strings.Split(string(b), "\n") {
		if m := firstSeenSed.FindAllStringSubmatch(line, -1); m != nil {
			found = append(found, m[len(m)-1][1])
		}
	}
	return strings.TrimRight(strings.Join(found, "\n"), "\n")
}

// roundsOfFormat：rounds/ 下各文件接起来当一串 JSON 读，这种格式的各轮；有一处读不出就当没有。
func roundsOfFormat(home, format string) []Value {
	var all []byte
	var names []string
	filepath.WalkDir(filepath.Join(home, "rounds"), func(p string, d os.DirEntry, err error) error {
		if err == nil && d.Type().IsRegular() && strings.HasSuffix(d.Name(), ".json") {
			names = append(names, p)
		}
		return nil
	})
	sort.Strings(names)
	for _, n := range names {
		b, _ := os.ReadFile(n)
		all = append(all, b...)
	}
	values, ok := parseJQ(all)
	if !ok {
		return nil
	}
	var out []Value
	for _, v := range values {
		if v.k == kObject && is(get(v, "format"), format) {
			out = append(out, v)
		}
	}
	return out
}

// ---------- 一轮 ----------

type roundRun struct {
	c          *capturer
	id         string
	trigger    string
	started    string
	startEpoch int64
	limit      int64
	lock       string
	held       bool
	delivered  string
	state      Value
	cfg        Value
	program    string
	plugin     string
	skill      string
	rules      string
	prompts    string
	plan       plan
	planBroken bool
	send       *sendOutcome
	sendRan    bool
}

func randomHex(n int) string {
	b := make([]byte, n)
	rand.Read(b)
	return hex.EncodeToString(b)
}

func (c *capturer) round(trigger string) {
	r := &roundRun{c: c, trigger: trigger, limit: roundLimit(), lock: filepath.Join(c.home, "round.lock")}
	r.id = time.Now().UTC().Format("20060102T150405Z") + "-" + randomHex(4)
	r.started = nowISO()
	r.startEpoch = time.Now().Unix()
	if !r.enterLock() {
		return
	}
	defer r.releaseLock()
	activeRound = r
	defer func() { activeRound = nil }()
	for _, dir := range []string{"rounds", "results", "delivered", "work"} {
		if !privateDir(filepath.Join(c.home, dir), false) {
			return
		}
	}
	prefix, _, _ := strings.Cut(c.format, "/")
	privateDir(filepath.Join(c.home, "delivered", prefix), false)
	r.delivered = filepath.Join(c.home, "delivered", c.format+".jsonl")
	r.state = Obj("taken", Int(0), "accepted", Int(0), "nulls", Int(0), "rejected", Int(0), "calls", Arr(), "mismatches", Arr(), "imports", Arr(),
		"usage", Null, "exit_code", Null, "failure", Null, "report", Null, "backlog", Null)
	r.run()
	record := Obj("round_id", Str(r.id), "agent", Str(c.agent), "format", Str(c.format), "trigger", Str(trigger), "started_at", Str(r.started),
		"finished_at", Str(nowISO())).Merge(r.state)
	replaceFile(filepath.Join(c.home, "rounds", r.id+".json"), record.JSON()+"\n", c.work)
	// 只留最近 400 份。
	var names []string
	for name := range listNames(filepath.Join(c.home, "rounds")) {
		names = append(names, name)
	}
	sort.Sort(sort.Reverse(sort.StringSlice(names)))
	for i, name := range names {
		if i >= 400 {
			os.Remove(filepath.Join(c.home, "rounds", name))
		}
	}
}

func (r *roundRun) enterLock() bool {
	if err := os.Mkdir(r.lock, 0o700); err != nil {
		if !lockStale(r.lock) {
			return false
		}
		if os.Rename(r.lock, filepath.Join(r.c.work, "stale-lock")) != nil {
			return false
		}
		if os.Mkdir(r.lock, 0o700) != nil {
			return false
		}
	}
	r.held = true
	os.Chmod(r.lock, 0o700)
	os.WriteFile(filepath.Join(r.lock, "owner"),
		[]byte(`{"pid":`+strconv.Itoa(os.Getpid())+`,"round_id":"`+r.id+`","started_at":"`+r.started+`"}`+"\n"), 0o600)
	return true
}

// 只删自己的锁：这一轮被判为无主、另一轮接手以后，锁里的 owner 已是别人的。
func (r *roundRun) releaseLock() {
	if !r.held {
		return
	}
	r.held = false
	if b, err := os.ReadFile(filepath.Join(r.lock, "owner")); err == nil && bytes.Contains(b, []byte(`"round_id":"`+r.id+`"`)) {
		os.RemoveAll(r.lock)
	}
}

// fail：这一轮的第一个失败记下来，后面的不覆盖。
func (r *roundRun) fail(f Value) {
	if !get(r.state, "failure").Truthy() {
		r.state = r.state.With("failure", f)
	}
}

func (r *roundRun) left() int64 { return r.limit - time.Now().Unix() + r.startEpoch }

func (r *roundRun) run() {
	c := r.c
	config, _ := readJSONFile(filepath.Join(c.home, "config.json"))
	cfg, ok := roundConfig(config, c.agent, c.format)
	if !ok {
		r.fail(failure("other", "config_changed"))
		return
	}
	r.cfg = cfg
	if r.program = locateProgram(c.agent); r.program == "" {
		r.fail(failure("program_missing", "not_found"))
		return
	}
	if r.plugin, r.skill = worldSkill(c.agent); r.skill == "" {
		r.fail(failure("world_unavailable", "world_plugin_missing"))
		return
	}
	prompts, err1 := readText(filepath.Join(pluginRoot(), "hooks", "round-prompt.md"))
	skill, err2 := readText(r.skill)
	if err1 != nil || err2 != nil {
		r.fail(failure("world_unavailable", "skill_rules_missing"))
		return
	}
	r.prompts = prompts
	rulesFrom, ok := try(func() string { return promptSection(prompts, "rules-from") })
	rules, found := skillRules(skill, rulesFrom)
	if !ok || !found {
		r.fail(failure("world_unavailable", "skill_rules_missing"))
		return
	}
	r.rules = rules
	r.makePlan()
	r.settle()
	for i := 0; !r.planBroken && i < len(r.plan.judge); i++ {
		switch r.judgeBatch(i) {
		case 1:
			return
		case 2:
			i = len(r.plan.judge)
		}
	}
	r.makePlan()
	r.settle()
	if !r.planBroken && len(r.plan.send)+len(r.plan.readback) > 0 {
		if !r.sendBatch() {
			return
		}
	}
	r.makePlan()
	r.reportRun()
}

// readText 读一个文本文件（jq 的 --rawfile）：不合法的 UTF-8 换成 U+FFFD。Windows 上的检出可能是 CRLF，一律按 LF 读。
func readText(path string) (string, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	return strings.ReplaceAll(string(jqValidUTF8(b)), "\r\n", "\n"), nil
}

type namedFile struct {
	name   string
	joined string
}

// labeledFiles：一个目录（含子目录）下的 entry-*.json，按 capture.sh 的 labeled_lines 与 round.jq 的 by_file：
// 文件名去掉 .json，内容按行接回去（末尾的换行去掉）；空文件不算。
func labeledFiles(dir string) []namedFile {
	byName := map[string][]string{}
	for _, f := range entryFiles(dir) {
		b, err := os.ReadFile(f)
		if err != nil || len(b) == 0 {
			continue
		}
		name := strings.TrimSuffix(filepath.Base(f), ".json")
		text := string(jqValidUTF8(b))
		byName[name] = append(byName[name], strings.Split(strings.TrimSuffix(text, "\n"), "\n")...)
	}
	names := make([]string, 0, len(byName))
	for n := range byName {
		names = append(names, n)
	}
	sort.Strings(names)
	out := make([]namedFile, len(names))
	for i, n := range names {
		out[i] = namedFile{n, strings.Join(byName[n], "\n")}
	}
	return out
}

// makePlan：队列、results/、delivered/ 读一遍，算这一轮该做什么。读不出的文件只跳过它自己。
func (r *roundRun) makePlan() {
	c := r.c
	var queue []Value
	for _, v := range byFile(labeledFiles(c.queue)) {
		queue = append(queue, v.value)
	}
	var results []namedValue
	if len(listNames(filepath.Join(c.home, "results"))) > 0 {
		results = byFile(labeledFiles(filepath.Join(c.home, "results")))
	}
	deliveredRaw, _ := readText(r.delivered)
	p, ok := try(func() plan {
		var mine []namedValue
		for _, x := range results {
			if is(get(x.value, "format"), c.format) {
				mine = append(mine, x)
			}
		}
		return planRound(queue, mine, deliveredRaw, promptSection(r.prompts, "omitted"))
	})
	r.plan, r.planBroken = p, !ok
}

// applyEffects：先把 delivered 记上，再删队列文件和 results/（读增量时先列队列、再读 delivered，这个顺序下不会重排）。
func (r *roundRun) applyEffects(e effects) {
	c := r.c
	if len(e.deliver) > 0 {
		f, err := os.OpenFile(r.delivered, os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o600)
		if err == nil {
			f.WriteString(strings.Join(e.deliver, "\n") + "\n")
			f.Close()
		}
	}
	for _, name := range e.remove {
		os.Remove(filepath.Join(c.queue, name+".json"))
		os.Remove(filepath.Join(c.home, "results", name+".json"))
	}
	for _, w := range e.write {
		target := filepath.Join(c.home, "results", w.name+".json")
		// 新判断只在还没有这一条时写：已有的判断不改，重送用的就是落盘的那一份。
		if w.replace {
			replaceFile(target, w.value.JSON()+"\n", c.work)
		} else {
			createFile(target, w.value.JSON()+"\n", c.work)
		}
	}
}

func (r *roundRun) settle() {
	if r.planBroken {
		return
	}
	e := settleEffects(r.plan, r.id, nowISO())
	r.applyEffects(e)
	nulls := 0
	for _, line := range e.deliver {
		if v, _ := fromJSON(line); is(get(v, "status"), "null") {
			nulls++
		}
	}
	r.state = r.state.With("nulls", add(get(r.state, "nulls"), Int(int64(nulls))))
}

// judgeBatch 交 0（照常）、1（失败，这一轮到此为止）、2（时间不够，不再起新的一批）。
func (r *roundRun) judgeBatch(i int) int {
	limit := r.limit
	budget := r.left() - limit*9/20
	if budget <= limit/20 {
		return 2
	}
	budget = min(budget, limit/4)
	batch := r.plan.judge[i]
	prompt, ok := try(func() string {
		return judgePrompt(promptSection(r.prompts, "judge"), trimRightJQ(r.rules), r.cfg, batch) + "\n"
	})
	if !ok {
		prompt = ""
	}
	result := r.call("judge", budget, prompt)
	var outcome judgeOutcome
	if result.failure.Truthy() {
		outcome = judgeOutcome{failure: result.failure}
	} else {
		o, ok := try(func() judgeOutcome { return judgeOutcomeOf(result, batch, r.cfg) })
		if !ok {
			return 1
		}
		outcome = o
	}
	if !outcome.failure.IsNull() {
		r.fail(outcome.failure)
		return 1
	}
	e, ok := try(func() effects { return judgeEffects(outcome, r.c.format, r.id, nowISO()) })
	if !ok {
		r.fail(failure("other", "effects_unreadable"))
		return 1
	}
	r.applyEffects(e)
	mismatches := each(get(r.state, "mismatches"))
	for _, m := range outcome.mismatches {
		mismatches = append(mismatches, m.Merge(Obj("call", Str("judge"))))
	}
	for _, name := range outcome.unanswered {
		mismatches = append(mismatches, Obj("name", Str(name), "reason", Str("unanswered"), "call", Str("judge")))
	}
	r.state = r.state.With("taken", add(get(r.state, "taken"), Int(int64(len(outcome.accepted)+len(outcome.invalid))))).
		With("mismatches", ArrOf(append([]Value{}, mismatches...)))
	return 0
}

func (r *roundRun) sendBatch() bool {
	limit := r.limit
	budget := min(r.left()-limit/4, limit/5)
	if budget < 1 {
		r.fail(failure("other", "no_time_to_send"))
		return false
	}
	increments, ok := try(func() []Value { return incrementsOf(r.plan.send, r.cfg, r.id) })
	prompt, _ := try(func() string {
		if !ok {
			raise("increments")
		}
		return sendPrompt(promptSection(r.prompts, "send"), promptSection(r.prompts, "send-readback"), promptSection(r.prompts, "send-ingest"),
			r.cfg, increments, r.plan.readback) + "\n"
	})
	result := r.call("send", budget, prompt)
	r.sendRan = true
	built := ok
	outcome, ok := try(func() *sendOutcome { return sendOutcomeOf(result, increments) })
	if !ok || !built {
		outcome = nil
	}
	r.send = outcome
	e, ok := try(func() effects { return sendEffects(r.plan, outcome, r.id, nowISO()) })
	if !ok {
		r.fail(failure("other", "effects_unreadable"))
		return false
	}
	r.applyEffects(e)
	if outcome != nil {
		accepted := 0
		imports := each(get(r.state, "imports"))
		for _, line := range e.deliver {
			v, _ := fromJSON(line)
			if is(get(v, "status"), "imported") {
				accepted++
			}
			if !get(v, "import_id").IsNull() {
				imports = append(imports, Obj("item_id", get(v, "item_id"), "item_version", get(v, "item_version"), "import_id", get(v, "import_id")))
			}
		}
		mismatches := each(get(r.state, "mismatches"))
		rejected := 0
		var sendErrors []Value
		for _, inc := range outcome.increments {
			if inc.sent && !inc.exact {
				mismatches = append(mismatches, Obj("items", strs(inc.items), "reason", Str("copy_mismatch"), "call", Str("send")))
			}
			rejected += len(inc.rejected)
			if !inc.err.IsNull() {
				sendErrors = append(sendErrors, Obj("items", strs(inc.items), "error", inc.err))
			}
		}
		for _, names := range outcome.unknown {
			mismatches = append(mismatches, Obj("items", strs(names), "reason", Str("unknown_import"), "call", Str("send")))
		}
		r.state = r.state.With("accepted", add(get(r.state, "accepted"), Int(int64(accepted)))).
			With("imports", ArrOf(append([]Value{}, imports...))).
			With("mismatches", ArrOf(append([]Value{}, mismatches...))).
			With("rejected", add(get(r.state, "rejected"), Int(int64(rejected)))).
			With("send_errors", ArrOf(sendErrors))
	}
	if !result.failure.IsNull() {
		r.fail(result.failure)
		return false
	}
	return true
}

func (r *roundRun) reportRun() {
	c := r.c
	budget := min(r.left(), r.limit/4)
	if budget < 1 {
		r.state = r.state.With("report", Obj("status", Str("skipped"), "reason", Str("no_time")))
		return
	}
	files := transcriptTotals(c.home, c.format)
	var args Value
	hasArgs := false
	if !r.planBroken {
		args, hasArgs = try(func() Value {
			return reportArgs(r.cfg, r.id, r.started, nowISO(), r.plan, files, r.send, get(r.state, "taken"))
		})
	}
	if !hasArgs {
		args = Null
	}
	prompt, _ := try(func() string { return reportPrompt(promptSection(r.prompts, "report"), args) + "\n" })
	result := r.call("report", budget, prompt)
	report, ok := try(func() Value {
		var runs []toolCall
		for _, call := range result.calls {
			if is(call.tool, "world_app_sources_report_run") {
				runs = append(runs, call)
			}
		}
		parsedError := func(call toolCall) Value {
			if v, ok := fromJSONText(call.text); ok {
				return v
			}
			return Null
		}
		if len(runs) == 0 {
			return Obj("status", Str("not_called"))
		}
		for _, call := range runs {
			if equal(call.args, args) && !call.failed && get(parsedError(call), "error").IsNull() {
				return Obj("status", Str("reported"))
			}
		}
		for _, call := range runs {
			if !equal(call.args, args) {
				return Obj("status", Str("copy_mismatch"))
			}
		}
		code := Null
		for _, call := range runs {
			v := parsedError(call)
			var x Value
			if e := get(v, "error"); e.k == kObject || e.k == kNull {
				x = get(e, "code")
			} else {
				x = Null
			}
			if x.Truthy() && code.IsNull() {
				code = x
			}
		}
		return Obj("status", Str("failed"), "error", code)
	})
	if ok {
		r.state = r.state.With("report", report).With("backlog", get(args, "pending_count"))
	}
}

// fromJSONText 是 .text | try fromjson catch null。
func fromJSONText(v Value) (Value, bool) {
	if v.k != kString {
		return Null, false
	}
	return fromJSON(v.s)
}

// transcriptTotals：位置文件里这种格式的文件数和已读字节；有一处读不出（或类型不对）就是 null。
func transcriptTotals(home, format string) Value {
	var all []byte
	var names []string
	filepath.WalkDir(filepath.Join(home, "transcripts"), func(p string, d os.DirEntry, err error) error {
		if err == nil && d.Type().IsRegular() && strings.HasSuffix(d.Name(), ".json") {
			names = append(names, p)
		}
		return nil
	})
	sort.Strings(names)
	for _, n := range names {
		b, _ := os.ReadFile(n)
		all = append(all, b...)
	}
	out, ok := try(func() Value {
		values, ok := parseJQ(all)
		if !ok {
			raise("parse")
		}
		var offsets []Value
		count := 0
		for _, v := range values {
			if is(get(v, "format"), format) {
				count++
				offsets = append(offsets, alt(get(v, "offset"), Int(0)))
			}
		}
		return Obj("count", Int(int64(count)), "bytes", alt(sum(offsets), Int(0)))
	})
	if !ok {
		return Null
	}
	return out
}

// ---------- 一次模型调用 ----------

func (r *roundRun) cliArgs(kind string) []string {
	if r.c.agent == "claude" {
		tools := make([]string, len(roundTools[kind]))
		for i, t := range roundTools[kind] {
			tools[i] = claudePrefix + t
		}
		args := []string{"-p", "--no-session-persistence", "--setting-sources", "", "--plugin-dir", r.plugin, "--tools", "",
			"--allowedTools", strings.Join(tools, ",")}
		if hidden := r.hiddenTools(kind); hidden != "" {
			args = append(args, "--disallowedTools", hidden)
		}
		model := os.Getenv("TKOS_CAPTURE_CLAUDE_MODEL")
		if model == "" {
			model = "sonnet"
		}
		return append(args, "--permission-mode", "dontAsk", "--output-format", "stream-json", "--verbose", "--model", model)
	}
	return []string{"exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "--sandbox", "read-only", "-C", filepath.Join(r.c.home, "work"),
		"-c", "features.shell_tool=false", "-c", "features.view_image=false", "-c", `web_search="disabled"`,
		"-c", "tools.experimental_request_user_input.enabled=false", "-c", "agents.enabled=false", "-c", "features.goals=false",
		"-c", "features.sleep_tool=false", "-c", "features.image_generation=false", "-c", "features.tool_suggest=false", "-c", "features.apps=false",
		"-c", "cloud.skills.enabled=false", "-c", "features.code_mode=false",
		"-c", `mcp_servers.world.url="` + worldURL + `"`, "-c", "mcp_servers.world.enabled_tools=" + strs(roundTools[kind]).JSON(),
		"-c", `mcp_servers.world.default_tools_approval_mode="approve"`, "-c", "mcp_servers.world.required=true",
		"-c", `mcp_servers.world.omit_tools_from=["deferred","code_mode"]`, "--json", "-"}
}

// hiddenTools：world-tools.json 里学到的、这次用不到的 world 工具（全名，逗号分隔）。
func (r *roundRun) hiddenTools(kind string) string {
	b, err := os.ReadFile(filepath.Join(r.c.home, "world-tools.json"))
	if err != nil {
		return ""
	}
	values, ok := parseJQ(b)
	if !ok {
		return ""
	}
	var lines []string
	for _, v := range values {
		lines = append(lines, hiddenTools(v, kind))
	}
	return strings.Join(lines, "\n")
}

// call：一次模型调用，最多等 limit 秒。
func (r *roundRun) call(kind string, limit int64, prompt string) cliResult {
	c := r.c
	tmp := filepath.Join(c.work, "tmp")
	os.MkdirAll(tmp, 0o700)
	// 提示词从文件交给标准输入，两路输出写进文件（同 capture.sh 的重定向）：Node 写的 CLI 往管道写时，进程一退出没写完的就丢了。
	files := [3]string{filepath.Join(c.work, "prompt"), filepath.Join(c.work, "out"), filepath.Join(c.work, "err")}
	os.WriteFile(files[0], []byte(prompt), 0o600)
	run := runCLI(r.program, r.cliArgs(kind), childEnv(c.agent, r.program, tmp, r.id), filepath.Join(c.home, "work"), files, max(limit, 1))
	errTail := run.stderr
	if len(errTail) > 4000 {
		errTail = errTail[len(errTail)-4000:]
	}
	if c.agent == "claude" {
		tidyClaude(filepath.Join(c.home, "work"))
	}
	result, ok := try(func() cliResult {
		var rows []Value
		for _, line := range strings.Split(strings.TrimSuffix(string(jqValidUTF8(run.stdout)), "\n"), "\n") {
			if v, ok := fromJSON(line); ok && v.Truthy() {
				rows = append(rows, v)
			}
		}
		var res cliResult
		if c.agent == "claude" {
			res = parseClaude(rows)
		} else {
			res = parseCodex(rows)
		}
		res.failure = classify(res, c.agent, run.status, run.timedOut, string(jqValidUTF8(errTail)))
		return res
	})
	if !ok {
		result = cliResult{failure: failure("other", "output_unreadable"), worldTools: Null, usage: Null, requests: Null}
	}
	if c.agent == "claude" {
		r.learnTools(result)
	}
	visible := Null
	if result.worldTools.k == kArray {
		visible = Int(int64(len(result.worldTools.arr)))
	}
	call := Obj("kind", Str(kind), "exit_code", Int(int64(run.status)), "seconds", Int(run.seconds), "timed_out", Bool(run.timedOut),
		"failure", result.failure, "usage", result.usage, "visible_tools", visible, "requests", result.requests)
	r.state = r.state.With("calls", add(get(r.state, "calls"), Arr(call))).With("exit_code", Int(int64(run.status)))
	if !result.usage.IsNull() {
		u := get(r.state, "usage")
		r.state = r.state.With("usage", Obj(
			"input_tokens", add(alt(get(u, "input_tokens"), Int(0)), get(result.usage, "input_tokens")),
			"cached_input_tokens", add(alt(get(u, "cached_input_tokens"), Int(0)), get(result.usage, "cached_input_tokens")),
			"output_tokens", add(alt(get(u, "output_tokens"), Int(0)), get(result.usage, "output_tokens"))))
	}
	return result
}

// learnTools：init 里列过的 world 工具名并进 world-tools.json；文件坏了就只按这一次的重写。
func (r *roundRun) learnTools(result cliResult) {
	file := filepath.Join(r.c.home, "world-tools.json")
	var next []string
	if b, err := os.ReadFile(file); err == nil {
		if values, ok := parseJQ(b); ok {
			for _, v := range values {
				next = append(next, knownTools(v, result.worldTools).JSON())
			}
		}
	}
	if len(next) == 0 {
		next = []string{knownTools(Null, result.worldTools).JSON()}
	}
	content := strings.Join(next, "\n") + "\n"
	if old, err := os.ReadFile(file); err == nil && string(old) == content {
		return
	}
	replaceFile(file, content, r.c.work)
}

type cliRun struct {
	status   int
	timedOut bool
	seconds  int64
	stdout   []byte
	stderr   []byte
}

// activeRound：正在跑的一轮，收到 TERM 时由 cleanup 结束它的子进程、放掉锁。
var activeRound *roundRun
