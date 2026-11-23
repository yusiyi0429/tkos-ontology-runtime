---------------------------- MODULE CaptureQueue ----------------------------
(***************************************************************************)
(* World Capture 后台轮的队列、批量判断、重试与退避                          *)
(* （plugins/world-capture/launcher 的 Go 启动程序）。核四条规则：             *)
(*   CandidateLeaves：入队的候选最终都出队：判成后送进 world、判为 null 落盘，  *)
(*     或判不成的单独判满 3 次按 null 落盘（judge_failed）。                  *)
(*   GapRecovers：一条毒条目（每次都让所在的批答坏、每次都被漏判，或每次都让   *)
(*     判断调用本身失败，报错看着像哪一类都行）不会让这种格式的两轮间隔一直    *)
(*     停在 4 小时（#462）。                                                 *)
(*   LoginRecovery：登录类失败之后，本人登录好、过了 30 分钟，间隔就不再挡   *)
(*     下一轮（#474）。                                                      *)
(*   NoGoodDropped：环境故障（每一次判断调用都失败、准备照常）期间，不是毒条目 *)
(*     的候选不会按 judge_failed 落盘。                                       *)
(*                                                                         *)
(* 一种格式；两条候选，各在自己的会话里，其中一条是毒条目；两个同时跑的钩子；  *)
(* 一次登录失效、一次非登录类的调用失败、一段环境故障。时间按 30 分钟一格。     *)
(* 每个动作上方的注释写着它对应的代码。用法、覆盖清单与同步提交见              *)
(* .claude/skills/verify-capture-queue/SKILL.md。                          *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS
    Items,        \* 候选（队列条目的 item_id@item_version），各在自己的会话里
    Poison,       \* 毒条目
    PoisonModes,  \* 毒条目所在的批会怎样，每次从中任选一种：
                  \*   "unreadable"：回复里读不出 results（answer_unreadable），整批没判成
                  \*   "missed"：别的照常判，就是漏了它的 key（unanswered / no_result）
                  \*   "callFails"：判断那次调用本身失败，紧跟着的探针照常成功。报错归成哪一类（CallClasses）跟环境
                  \*     坏没坏无关：CLI 把这一批的原文回显进报错、原文里碰巧有限流或登录的字样，看着就像环境的问题
    Flaky,        \* 别的候选模型也可能答坏、漏判、交不合规的结果，world 也可能 422 拒收
    Hooks,        \* 同时在跑的钩子进程（Claude Code、Codex 的会话每轮结束各起一个）
    MaxBreaks,    \* world 或模型的登录失效几次
    Transient,    \* 整轮停下的非登录类调用失败（网络、模型服务不可用、准备时的超时或选择已变）几次
    EnvFaults,    \* 环境故障几段（每段可以连着好几轮）：故障期间每一次判断调用都按别的类失败，探针也一样，
                  \* 准备、送出、回执照常（判断另带一组参数，CLI 不认其中一个时就是这样）
    \* 下面每个开关是代码里的一道防线（anchors.tsv 记着每道防线在代码里的那一行）。CaptureQueue.cfg 按现有代码
    \* 全设 TRUE；mutations/ 里每份配置关掉一个或几个，证明它守的那条规则真会失败。#462 之前两道都没有，
    \* #474 之前没有第三道；第四道补上之前，判断调用本身失败整轮停下、什么都不记（原来记在 gaps/ 里）；
    \* 第五道补上之前，第四道把环境故障也记到候选头上；第六道补上之前，只有别的类的失败才走第四、五道，
    \* 报错看着像登录、网络、限流的，整轮停下、什么都不记。
    JudgeFailureCap,   \* #462 rules.go judgeEffects：单独判失败满 3 次（limitJudgeAlone）按 null 落盘，dropped judge_failed
    AloneBatch,        \* #462 rules.go judgeAlone 与 planRound 装批：判断失败过的候选单独成一批
    LoginNoDoubling,   \* #474 rules.go gate：登录类失败（login_invalid、world_unavailable）不翻倍、不计数
    CallFailureCounts, \* round.go judgeBatch、rules.go judgeOutcomeOf：判断那次调用本身失败也算这一批没判成（call_failed），
                       \* 接着判下一批、送出；关掉时一律整轮停下（return 1），什么都不记
    JudgeProbe,        \* round.go probe：记 call_failed 之前先发一次探针（同样的命令行和提示词，只放一条内置的无害候选），
                       \* 探针也失败就是环境的问题，这一轮到此为止，这一批什么都不记
    ProbeAnyClass      \* round.go judgeBatch：判断调用不论报成哪一类失败都发探针，不看失败的类（类是按报错字样认的，
                       \* 分不清是这一批的内容还是环境）

ASSUME Poison \in Items
ASSUME PoisonModes # {} /\ PoisonModes \subseteq {"unreadable", "missed", "callFails"}

None == "none"
Cap == 8              \* 间隔上限 14400 秒，按 30 分钟一格
LimitBatches == 5     \* rules.go limitBatches：一轮最多 5 批
LimitBatch == 30      \* rules.go limitBatch：每批最多 30 条候选
LimitJudgeAlone == 3  \* rules.go limitJudgeAlone
Min(a, b) == IF a < b THEN a ELSE b
Range(s) == {s[k] : k \in DOMAIN s}

\* results/<名字>.json。res 是 result 键（none 表示没有这个键：没有文件，或等重判、判失败过）；
\* fails 是 judge_failures 的条数（2 表示 2 条及以上），alone 是其中 alone 为真的条数，
\* soft 是第一条为「和别的候选一起整批答坏」（alone 为假、reason 为 answer_unreadable）；
\* att、rej 是 attempt 与有没有 rejected（不合规或被 world 422 拒收后等重判）。
Rec == [res : {"none", "null", "value"}, fails : 0..2, alone : 0..LimitJudgeAlone,
        soft : BOOLEAN, att : 0..2, rej : BOOLEAN]
Fresh == [res |-> "none", fails |-> 0, alone |-> 0, soft |-> FALSE, att |-> 0, rej |-> FALSE]

VARIABLES
    order,        \* 入队的先后（first_seen_at）；每条只入队一次
    q,            \* queue/<格式>/<名字>.json 在
    rec,          \* results/<名字>.json，见 Rec
    elapsed,      \* 离 rounds/ 里最近一轮的 started_at 过了几格（最多 Cap）
    streak,       \* gate 从 rounds/ 读出的：末尾连着失败的轮数（最多 3）
    dbl,          \* gate 从 rounds/ 读出的：其中不是登录类的轮数（最多 3）
    lastLogin,    \* gate 从 rounds/ 读出的：最近一轮是登录类失败
    login,        \* world 与模型都登录着
    breaks,       \* 登录失效过几次
    transient,    \* 非登录类的调用失败用掉几次
    restore,      \* 本人重新登录以后还没起过轮："just"（还没过一格）、"waited"（过了至少一格）；否则 "none"
    fault,        \* 环境故障中：每一次判断调用都失败
    faults,       \* 环境故障开始过几段
    hook,         \* 每个钩子进程："idle"，或 decide 判了 run、还没 mkdir round.lock（"go"）
    lock,         \* round.lock 的主人（哪个钩子进程在跑这一轮）
    pc,           \* 持锁的这一轮走到哪一步："prepare"、"judge"、"send"
    batches,      \* 这一轮开头 planRound 排好的各批（每批是一组候选）
    bi,           \* 下一批是第几批
    failedBatch,  \* 这一轮有批进了 failed_batches
    lost          \* 历史变量，代码里没有：经单独判满 3 次按 null 落盘（judge_failed）的非毒条目

gateVars  == <<elapsed, streak, dbl, lastLogin>>
envVars   == <<login, breaks, transient, restore, fault, faults>>
roundVars == <<lock, pc, batches, bi, failedBatch>>
vars == <<order, q, rec, gateVars, envVars, hook, roundVars, lost>>

TypeOK ==
    /\ order \in Seq(Items) /\ Len(order) = Cardinality(Range(order))
    /\ q \in [Items -> BOOLEAN] /\ \A i \in Items : q[i] => i \in Range(order)
    /\ rec \in [Items -> Rec]
    /\ elapsed \in 0..Cap /\ streak \in 0..3 /\ dbl \in 0..3 /\ lastLogin \in BOOLEAN
    /\ login \in BOOLEAN /\ breaks \in 0..MaxBreaks /\ transient \in 0..Transient
    /\ restore \in {"none", "just", "waited"}
    /\ fault \in BOOLEAN /\ faults \in 0..EnvFaults
    /\ hook \in [Hooks -> {"idle", "go"}]
    /\ lock \in {None} \cup Hooks
    /\ pc \in {"idle", "prepare", "judge", "send"} /\ (pc = "idle") = (lock = None)
    /\ failedBatch \in BOOLEAN
    /\ lost \subseteq Items

-----------------------------------------------------------------------------
(* 间隔：rules.go gate（ADR-0024 决定九）。上一轮开始后至少隔 30 分钟；末尾连着  *)
(* 失败的轮里，不是登录类的有几轮，就翻几倍，最长 4 小时；最近一轮是登录类的，    *)
(* 照旧隔 30 分钟。streak、dbl、lastLogin 就是 gate 从 rounds/ 那一串记录里     *)
(* 往回数出来的 failed、doubling 和 loginRound(最后一轮)，到 3 封顶不改结果。   *)
Doubling == IF ~LoginNoDoubling THEN streak   \* #474 之前：gap = min(1800<<failed, 14400)
            ELSE IF lastLogin THEN 0 ELSE dbl
GapTicks == 2^Doubling                         \* 1800<<d 秒；d 到 3 就是 14400

\* round.go round()：r.run() 之后写 rounds/<round_id>.json，defer releaseLock 删 round.lock。
\* f 是这一轮的 failure（"none"、"login"、"other"），fb 是 failed_batches 不空；gate 两样都按失败算，
\* 只认 failure.class 是不是登录类。一轮不跨 30 分钟的格（硬时限 20 分钟），started_at 就是这一格。
EndRound(f, fb) ==
    LET failed == f # None \/ fb
    IN /\ streak' = IF failed THEN Min(streak + 1, 3) ELSE 0
       /\ dbl' = IF ~failed THEN 0 ELSE IF f = "login" THEN dbl ELSE Min(dbl + 1, 3)
       /\ lastLogin' = (f = "login")
       /\ elapsed' = 0
       /\ lock' = None
       /\ pc' = "idle"
       /\ batches' = <<>>
       /\ bi' = 0
       /\ failedBatch' = FALSE

-----------------------------------------------------------------------------
(* 排一轮：rules.go planRound。                                              *)

\* 候选：在队列里、results/ 里还没有 result。按入队先后排；各在自己的会话里，所以会话的先后
\* （按其中最早入队的候选）就是候选的先后。
Candidates(qq, rr) == SelectSeq(order, LAMBDA i : qq[i] /\ rr[i].res = "none")

\* rules.go judgeAlone：判断失败过的候选单独成一批；只失败过一次、是和别的候选一起整批答坏的，先照常装批。
JudgeAlone(r) == AloneBatch /\ r.fails > 0 /\ ~(r.fails = 1 /\ r.soft)

\* planRound 末尾的装批循环，逐行照抄：已有 5 批就跳过；当前批不空、且这一条要单独判、
\* 或当前批是单独成的一批、或已满 30 条，就封批另起；否则放进当前批。最后截到 5 批。
\* 每批 60000 字的限制不建模（两条候选放得下）。
RECURSIVE Pack(_, _, _, _, _)
Pack(rest, rr, cur, sealed, acc) ==
    IF rest = <<>>
    THEN LET all == IF cur = {} THEN acc ELSE Append(acc, cur)
         IN SubSeq(all, 1, Min(Len(all), LimitBatches))
    ELSE LET e == Head(rest)
             alone == JudgeAlone(rr[e])
         IN IF Len(acc) >= LimitBatches
            THEN Pack(Tail(rest), rr, cur, alone, acc)
            ELSE IF cur # {} /\ (alone \/ sealed \/ Cardinality(cur) >= LimitBatch)
                 THEN Pack(Tail(rest), rr, {e}, alone, Append(acc, cur))
                 ELSE Pack(Tail(rest), rr, cur \cup {e}, alone, acc)

Plan(qq, rr) == Pack(Candidates(qq, rr), rr, {}, FALSE, <<>>)

\* rules.go settleEffects 的 p.settle：已判为 null（含 judge_failed、invalid_increment 落的 null）的
\* 记进 delivered/、删队列文件和 results/。round.go applyEffects 先记 delivered/、再删队列文件。
SettledQ(qq, rr) == [i \in Items |-> qq[i] /\ rr[i].res # "null"]
SettledRec(qq, rr) == [i \in Items |-> IF qq[i] /\ rr[i].res = "null" THEN Fresh ELSE rr[i]]

-----------------------------------------------------------------------------
(* 判断的结果：rules.go judgeOutcomeOf 把回复对回候选，judgeEffects 落盘。      *)

\* 这一条的结局 o：null、value（合规的判断；没有 occurred_at 的落盘前改成 null，算 null），
\* unreadable（整批答坏），callFailed（判断调用本身失败，call_failed），missed（漏了它的 key，或有 key 没 result），
\* invalid（字段不合规）。
\* aloneB：这一批只有它一条候选（judgeOutcome.alone）。
FailedOutcomes == {"unreadable", "callFailed", "missed"}

Judged(r, o, aloneB) ==
    LET rowAtt == IF r.rej THEN r.att ELSE 0      \* planRound：等重判的行带上 stored 的 attempt
        alone2 == r.alone + (IF aloneB THEN 1 ELSE 0)
    IN CASE o \in {"null", "value"} ->
              \* 判断：改写 results/，attempt 加一，judge_failures、rejected 都不留
              [Fresh EXCEPT !.res = o, !.att = rowAtt + 1]
         [] o \in FailedOutcomes ->
              \* judge_failures 追加一笔（reason、alone），rejected、attempt 照留，留在队列。
              \* #462 之前什么都不记；记了但 AloneBatch、JudgeFailureCap 都关着时，这些计数没人读，两者一样。
              [r EXCEPT !.fails = Min(r.fails + 1, 2),
                        !.alone = Min(alone2, LimitJudgeAlone),   \* 到 3 封顶：只有上限读它
                        !.soft = IF r.fails = 0 THEN o \in {"unreadable", "callFailed"} /\ ~aloneB ELSE r.soft,
                        \* if alone >= limitJudgeAlone：result null，dropped judge_failed
                        !.res = IF JudgeFailureCap /\ alone2 >= LimitJudgeAlone THEN "null" ELSE "none"]
         [] o = "invalid" ->
              \* 不合规算被拒一次：attempt 到 2 按 null 落盘（invalid_increment），否则等重判。
              \* 新写的这一份没有 judge_failures（照代码：Obj 重写，不带原来的键）。
              IF rowAtt + 1 >= 2 THEN [Fresh EXCEPT !.res = "null", !.att = 2]
              ELSE [Fresh EXCEPT !.att = 1, !.rej = TRUE]

ItemOutcomes == {"null", "value"} \cup (IF Flaky THEN {"invalid", "missed"} ELSE {})

\* 判断调用正常返回时，这一批各条的结局（每种都是一个函数 B -> 结局）。
Answers(B) ==
    LET Unreadable == {[i \in B |-> "unreadable"]}
        PoisonMissed == {f \in [B -> ItemOutcomes \cup {"missed"}] :
                            /\ f[Poison] = "missed"
                            /\ \A i \in B \ {Poison} : f[i] \in ItemOutcomes}
    IN IF Poison \in B
       THEN (IF "unreadable" \in PoisonModes THEN Unreadable ELSE {})
            \cup (IF "missed" \in PoisonModes THEN PoisonMissed ELSE {})
       ELSE (IF Flaky THEN Unreadable ELSE {}) \cup [B -> ItemOutcomes]

\* 这一批的判断调用会不会本身失败：环境故障期间每一批都会；毒条目的 callFails 跟着内容走。
CallFails(B) == fault \/ (Poison \in B /\ "callFails" \in PoisonModes)

\* 判断那次调用失败时报错归成哪一类：rules.go classify 按报错的字样认，和环境坏没坏无关。
\*   "login"：login_invalid、world_unavailable（gate 不翻倍的两类）；"busy"：网络、模型服务不可用、找不到程序；
\*   "other"：超时、退出码非 0、输出读不出。
CallClasses == {"login", "busy", "other"}
RoundClass(c) == IF c = "login" THEN "login" ELSE "other"   \* EndRound 只分登录类和别的类

\* 报错归成 c 类以后发不发探针：第四道补上之前一律整轮停下、不发；第五道补上之前不发；第六道补上之前只有别的类发。
Probes(c) == CallFailureCounts /\ JudgeProbe /\ (ProbeAnyClass \/ c = "other")
\* 不发探针也记 call_failed 的：第四道补上、第五道还没补上时的别的类。
CountsUnprobed(c) == CallFailureCounts /\ ~JudgeProbe /\ c = "other"

\* judgeEffects 按各条的结局 f 落盘；lost 记下经上限落盘的非毒条目。
Record(B, f) ==
    LET aloneB == Cardinality(B) = 1
    IN /\ rec' = [i \in Items |-> IF i \in B THEN Judged(rec[i], f[i], aloneB) ELSE rec[i]]
       /\ lost' = lost \cup {i \in B \ {Poison} : f[i] \in FailedOutcomes /\ Judged(rec[i], f[i], aloneB).res = "null"}

\* 接着判下一批；judgeBudget 不够时不再起新的一批（return 2），到判断之后。
NextBatch ==
    IF bi < Len(batches)
    THEN \/ bi' = bi + 1 /\ pc' = "judge"
         \/ bi' = bi /\ pc' = "send"
    ELSE bi' = bi /\ pc' = "send"

-----------------------------------------------------------------------------
(* 钩子：main.go worker() 先读增量（capture.go），再做起轮决定（round.go decide），*)
(* 判了 run 就在同一个进程里起这一轮（round.go round）。                       *)

\* capture.go readIncrement：先列队列、再读 delivered/，两边都没有这个名字才写 queue/<格式>/<名字>.json。
\* 只建模新条目第一次入队：同名条目再读到时两边总有一边有它，什么都不写（后台轮先记 delivered/、再删
\* 队列文件），所以这三步对这里的状态等于一步。
Capture(i) ==
    /\ i \notin Range(order)
    /\ order' = Append(order, i)
    /\ q' = [q EXCEPT ![i] = TRUE]
    /\ UNCHANGED <<rec, gateVars, envVars, hook, roundVars, lost>>

\* round.go decide：队列里有可判的候选或已判完、待送出的（planRound 的 p.due；会话里等后文的那段
\* 不建模，入队的候选都当可判），round.lock 不在，gate 不是 too_soon，就 run。三样是先后读的，不在一步里；
\* 这里合成一步，代价只是一轮比间隔早起，TwoHookRace 那份配置已经走得到。
Decide(h) ==
    /\ hook[h] = "idle"
    /\ lock = None
    /\ \E i \in Items : q[i]
    /\ elapsed >= GapTicks
    /\ hook' = [hook EXCEPT ![h] = "go"]
    /\ UNCHANGED <<order, q, rec, gateVars, envVars, roundVars, lost>>

\* round.go enterLock：os.Mkdir(round.lock)。建不成（另一轮在跑）就不起，这个进程到此为止。
\* 建成了：run() 先 makePlan、settle（上一轮判为 null、还没落地的这时落地），再按这一份计划判断。
\* 有要判的候选才准备（prepare），否则直接到「再排一次、送出」。
Begin(h) ==
    /\ hook[h] = "go"
    /\ hook' = [hook EXCEPT ![h] = "idle"]
    /\ IF lock # None
       THEN UNCHANGED <<order, q, rec, gateVars, envVars, roundVars, lost>>
       ELSE LET q1 == SettledQ(q, rec)
                rec1 == SettledRec(q, rec)
                plan == Plan(q1, rec1)
            IN /\ lock' = h
               /\ q' = q1
               /\ rec' = rec1
               /\ batches' = plan
               /\ bi' = 1
               /\ pc' = IF plan = <<>> THEN "send" ELSE "prepare"
               /\ failedBatch' = FALSE
               /\ restore' = "none"
               /\ UNCHANGED <<order, gateVars, login, breaks, transient, fault, faults, lost>>

-----------------------------------------------------------------------------
(* 一轮：round.go run()，持着 round.lock。                                     *)

\* round.go prepare：一次只带两个只读工具的调用。world 或模型没登录是登录类（login_invalid、
\* world_unavailable），网络、超时、选择已变、目标为空是别的类；失败就整轮停在这里（return）。
\* 环境故障不碍准备。
Prepare ==
    /\ pc = "prepare"
    /\ \/ /\ ~login
          /\ EndRound("login", FALSE)
          /\ UNCHANGED <<order, q, rec, envVars, hook, lost>>
       \/ /\ transient < Transient
          /\ transient' = transient + 1
          /\ EndRound("other", FALSE)
          /\ UNCHANGED <<order, q, rec, login, breaks, restore, fault, faults, hook, lost>>
       \/ /\ login
          /\ pc' = "judge"
          /\ UNCHANGED <<order, q, rec, gateVars, envVars, hook, lock, batches, bi, failedBatch, lost>>

\* round.go judgeBatch：一批一次判断调用（不带工具、不连 world）。
\*   调用本身失败，不论报成哪一类：紧接着发一次探针（round.go probe）。探针成功，judgeOutcomeOf 把整批记成
\*   call_failed，往下走；探针也失败，r.fail（记探针那次的失败类）、return 1，这一批什么都不记。这一批的调用和
\*   紧跟着的探针合成一步：两次调用相隔几秒，环境故障在两次之间开始或结束不建模。
\*   登录失效、网络或模型服务一时不可用（~login、Transient）：判断失败，探针照样失败，这一轮按那一类停下。
\*   正常返回：judgeOutcomeOf 对回候选，judgeEffects 写 results/，applyEffects 落盘；读不出 results 或调用
\*   失败的这一批记进 failed_batches，接着判下一批；judgeBudget 不够时不再起新的一批（return 2）。
\*   前面的调用占了时间、这一次没给满就超时：留给判断的时间用完了，探针没时间调（probe 交 2），这一批不记，
\*   不再起新的一批。第一批总给得满（准备最多用 limit/4），所以只在第二批起。
Judge ==
    /\ pc = "judge"
    /\ LET B == batches[bi]
       IN \/ /\ ~login                                   \* 模型那边没登录：login_invalid
             /\ EndRound("login", failedBatch)
             /\ UNCHANGED <<order, q, rec, envVars, hook, lost>>
          \/ /\ transient < Transient                    \* 网络、模型服务不可用
             /\ transient' = transient + 1
             /\ EndRound("other", failedBatch)
             /\ UNCHANGED <<order, q, rec, login, breaks, restore, fault, faults, hook, lost>>
          \/ /\ bi > 1                                   \* 没给满时间就超时
             /\ pc' = "send"
             /\ UNCHANGED <<order, q, rec, gateVars, envVars, hook, lock, batches, bi, failedBatch, lost>>
          \/ /\ CallFails(B)
             /\ \E c \in CallClasses :
                  \/ Probes(c) /\ fault /\ EndRound("other", failedBatch)   \* 探针也失败：环境的问题，记探针那次的
                  \/ ~Probes(c) /\ ~CountsUnprobed(c) /\ EndRound(RoundClass(c), failedBatch)  \* 不发探针，记判断那次的
             /\ UNCHANGED <<order, q, rec, envVars, hook, lost>>
          \/ /\ CallFails(B)
             /\ \E c \in CallClasses : IF Probes(c) THEN ~fault ELSE CountsUnprobed(c)  \* 探针成功，或不发探针就记
             /\ Record(B, [i \in B |-> "callFailed"])
             /\ failedBatch' = TRUE
             /\ NextBatch
             /\ UNCHANGED <<order, q, gateVars, envVars, hook, lock, batches>>
          \/ /\ ~fault
             /\ \E f \in Answers(B) :                    \* 只有 world 没登录时判断照样能做
                  /\ Record(B, f)
                  /\ failedBatch' = (failedBatch \/ \E i \in B : f[i] = "unreadable")
                  /\ NextBatch
                  /\ UNCHANGED <<order, q, gateVars, envVars, hook, lock, batches>>

\* round.go run() 判断之后：makePlan、settle（这一轮判为 null 的落地），有已判完待送出的才 sendBatch，
\* 再 reportRun（回执失败不算这一轮失败），最后 round() 写 rounds/、放锁。
\* sendBatch：一次带送出工具的调用。world 或模型没登录是登录类；网络、超时是别的类；都 return false，
\* 条目和落盘的判断留着。收到回执的记进 delivered/、移出队列（sendEffects）；422 SOURCE_ITEMS_REJECTED
\* 被点名的等重判，attempt 到 2 按 dropped 落地。环境故障不碍送出。
SendOutcomes == {"imported"} \cup (IF Flaky THEN {"rejected"} ELSE {})

Send ==
    /\ pc = "send"
    /\ LET q1 == SettledQ(q, rec)
           rec1 == SettledRec(q, rec)
           values == {i \in Items : q1[i] /\ rec1[i].res = "value"}
       IN IF values = {}
          THEN /\ q' = q1 /\ rec' = rec1
               /\ EndRound(None, failedBatch)
               /\ UNCHANGED <<order, envVars, hook, lost>>
          ELSE \/ /\ ~login
                  /\ q' = q1 /\ rec' = rec1
                  /\ EndRound("login", failedBatch)
                  /\ UNCHANGED <<order, envVars, hook, lost>>
               \/ /\ transient < Transient
                  /\ transient' = transient + 1
                  /\ q' = q1 /\ rec' = rec1
                  /\ EndRound("other", failedBatch)
                  /\ UNCHANGED <<order, login, breaks, restore, fault, faults, hook, lost>>
               \/ /\ login
                  /\ \E g \in [values -> SendOutcomes] :
                       LET gone == {i \in values : g[i] = "imported" \/ rec1[i].att >= 2}
                       IN /\ q' = [i \in Items |-> q1[i] /\ i \notin gone]
                          /\ rec' = [i \in Items |->
                                       IF i \in gone THEN Fresh
                                       ELSE IF i \in values THEN [Fresh EXCEPT !.att = rec1[i].att, !.rej = TRUE]
                                       ELSE rec1[i]]
                  /\ EndRound(None, failedBatch)
                  /\ UNCHANGED <<order, envVars, hook, lost>>

-----------------------------------------------------------------------------
(* 环境：时间、登录、判断调用的故障。                                          *)

\* 过 30 分钟。一轮不跨格：持锁时不走表（硬时限 20 分钟，到点 CLI 先收 TERM 再收 KILL）。
Tick ==
    /\ lock = None
    /\ elapsed < Cap \/ restore = "just"
    /\ elapsed' = Min(elapsed + 1, Cap)
    /\ restore' = IF restore = "none" THEN "none" ELSE "waited"
    /\ UNCHANGED <<order, q, rec, streak, dbl, lastLogin, login, breaks, transient, fault, faults, hook, roundVars, lost>>

\* world 的令牌被拒、没登录，或模型的账号登录失效。
Break ==
    /\ login /\ breaks < MaxBreaks
    /\ login' = FALSE
    /\ breaks' = breaks + 1
    /\ restore' = "none"
    /\ UNCHANGED <<order, q, rec, gateVars, transient, fault, faults, hook, roundVars, lost>>

\* 本人重新登录。
Restore ==
    /\ ~login
    /\ login' = TRUE
    /\ restore' = "just"
    /\ UNCHANGED <<order, q, rec, gateVars, breaks, transient, fault, faults, hook, roundVars, lost>>

\* 判断调用的环境故障开始（例如 CLI 升级后不认判断才用的参数、服务一直报错），任何两步之间都可以，包括一轮的两批之间。
FaultStart ==
    /\ ~fault /\ faults < EnvFaults
    /\ fault' = TRUE
    /\ faults' = faults + 1
    /\ UNCHANGED <<order, q, rec, gateVars, login, breaks, transient, restore, hook, roundVars, lost>>

\* 故障过去（本人升级或退回 CLI、服务恢复）。
FaultEnd ==
    /\ fault
    /\ fault' = FALSE
    /\ UNCHANGED <<order, q, rec, gateVars, login, breaks, transient, restore, faults, hook, roundVars, lost>>

\* 条目都出队以后什么都不做（不算死锁）。
Done ==
    /\ Range(order) = Items /\ \A i \in Items : ~q[i]
    /\ UNCHANGED vars

Init ==
    /\ order = <<>>
    /\ q = [i \in Items |-> FALSE]
    /\ rec = [i \in Items |-> Fresh]
    /\ elapsed = Cap              \* rounds/ 里还没有记录：gate 不挡
    /\ streak = 0 /\ dbl = 0 /\ lastLogin = FALSE
    /\ login = TRUE /\ breaks = 0 /\ transient = 0 /\ restore = "none"
    /\ fault = FALSE /\ faults = 0
    /\ hook = [h \in Hooks |-> "idle"]
    /\ lock = None /\ pc = "idle" /\ batches = <<>> /\ bi = 0 /\ failedBatch = FALSE
    /\ lost = {}

Next ==
    \/ \E i \in Items : Capture(i)
    \/ \E h \in Hooks : Decide(h) \/ Begin(h)
    \/ Prepare \/ Judge \/ Send
    \/ Tick \/ Break \/ Restore \/ FaultStart \/ FaultEnd
    \/ Done

\* 公平：本人一直在用 Agent（钩子不断触发），时间在走，登录失效了本人终究会重新登录，环境故障终究会过去，
\* 起了的轮会走完。模型怎么答、world 收不收不要求公平：哪一种都可能一直出现。
Spec ==
    /\ Init /\ [][Next]_vars
    /\ WF_vars(Tick) /\ WF_vars(Restore) /\ WF_vars(FaultEnd)
    /\ \A h \in Hooks : WF_vars(Decide(h)) /\ WF_vars(Begin(h))
    /\ WF_vars(Prepare) /\ WF_vars(Judge) /\ WF_vars(Send)

-----------------------------------------------------------------------------
(* 规则。                                                                    *)

\* 入队的候选最终都出队（判成后送进 world、判为 null 落盘、或按 null 落盘：judge_failed、
\* invalid_increment、422 拒收两次）。
CandidateLeaves == \A i \in Items : q[i] ~> ~q[i]

\* 只要队列里还有条目，两轮的间隔就不会从某一刻起一直停在 4 小时。
GapRecovers == []<>((\A i \in Items : ~q[i]) \/ GapTicks < Cap)

\* 最近一轮是登录类失败，本人登录好以后过了 30 分钟（其间没起过轮），间隔就不再挡。
LoginRecovery == (restore = "waited" /\ lastLogin) => elapsed >= GapTicks

\* 每一轮都在 gate 放行之后才起：上一轮开始后至少隔 GapTicks 格。
MinInterval == [][(lock = None /\ lock' # None) => elapsed >= GapTicks]_vars

\* 不是毒条目的候选不会经单独判满 3 次按 null 落盘。只在模型不乱答别的候选（Flaky 为假）时成立：
\* 那时别的候选只会因为和毒条目同批、或环境故障而判不成；和毒条目同批最多两次（第二次起就单独成批），
\* 都不是单独判的，数不上上限。
NoGoodDropped == lost = {}

=============================================================================
