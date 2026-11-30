---------------------------- MODULE AuthorityFence ----------------------------
(***************************************************************************)
(* 撤权栅栏：撤权一旦提交，之后没有治理动作能凭旧权限提交，也没有外部效果能凭旧 *)
(* 权限发出（ADR-0006：「撤权提交之后开始的事务，一律按新权限判定」「效果要按当 *)
(* 前权限派发」）。另外核效果任务队列的租约：过期的 worker 写不了终态、终态不再变、 *)
(* 尝试次数有上限、succeeded 一定送达过、任务最终会落到终态。                      *)
(* 还核控制面停写：freeze-writes（以及 set-registry、install-policy）提交之后，没   *)
(* 有治理动作再凭停写前读到的登记提交（ADR-0008 的窗口第 1 步靠它）。             *)
(* 以及读授权：revoke-read 一提交，之后没有 world 读再凭它给出内容（ADR-0029），  *)
(* 同撤指派。那个动作可以是一次读（act.kind = "read"），撤权可以是撤读授权。     *)
(*                                                                         *)
(* 一个动作、一次撤权、一次停写、若干 worker、一条 governance.dispatch 任务。每个动作上方注 *)
(* 释写着它对应的代码。用法、覆盖清单与同步提交见                                 *)
(* .claude/skills/verify-authority-fence/SKILL.md。                          *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS
    Workers,      \* worker 进程（各自的 RUNTIME_WORKER_ID）
    MaxAttempts,  \* runtime_tasks.max_attempts；governance.dispatch 用 enqueue_task 的默认 5
    \* 下面每个开关是代码里的一道防线。AuthorityFence.cfg 按现有代码全设 TRUE；
    \* mutations/ 里每份配置关掉一个，证明它守的那条规则真会失败。
    RecheckUnderFence,         \* db.authenticate：取栅栏之后重读凭证、主体与角色
    RevokeTakesFence,          \* 每条撤权路径在改权限前锁 gov_scopes 那一行（推进 auth_epoch 或 FOR UPDATE）
    DispatchRechecksAuthority, \* effects.governance_dispatch：栅栏内重查主体与 required_assignment_ids
    PostUnderFence,            \* effects.governance_dispatch：POST 发生在派发事务提交、放开栅栏之前
    FinalizeChecksLease,       \* repository.succeed_task / fail_task：按 lease_owner、lease_token、未过期做 CAS
    RetryChecksAttempts,       \* repository.fail_task：attempt < max_attempts 才回 retryable
    ClaimOnlyOpen,             \* repository.claim_task：只认领 queued、retryable
    AckChecked,                \* effects.governance_dispatch：2xx 且回执里 effect_key 相符才算成功
    WorkerRecovers,            \* worker.run_once：每轮先跑 recover_expired_tasks
    GateUnderFence,            \* 协议门（gate_target_action、resolve_creation、gate_world_action）在取栅栏之后读登记与策略
    FreezeWaitsForFence,       \* 停写的 INSERT 等栅栏：外键 scope_id -> gov_scopes 的检查取 FOR KEY SHARE，
                               \* 与栅栏的 FOR UPDATE 冲突。代码里没有写明的一道防线，靠外键与锁模式两样
    ReadScopeUnderFence        \* world_read_policy.reading：读策略与读授权（load）在取栅栏之后、同一事务里读，不跨事务留

None == "none"
Terminal == {"succeeded", "failed"}
Idle == [pc |-> "idle", token |-> 0, outcome |-> "none"]

VARIABLES
    lock,        \* 谁持有 gov_scopes 这家公司那一行的行锁：None、"act"、"rev"、"frz" 或某个 worker
    credActive,  \* 已提交的：动作用的凭证没被吊销
    roleActive,  \* 已提交的：主体有效，且有当前策略允许的有效角色分配
    grantActive, \* 已提交的：读要凭的那条读授权（gov_read_grants）没到期、没撤销
    writable,    \* 已提交的：动作那个协议版本的当前支持登记 can_create/can_write 为真（没被停写）
    act,         \* 治理动作或一次 world 读 [pc, kind, cred, role, gate, grant]；cred、role、gate、grant 是它取栅栏之前
                 \* 读到的值，读过了 ActRecheck 之后 grant 是这次读凭不凭授权给内容
    rev,         \* 撤权 [pc, kind]，kind 是吊销凭证、撤角色还是撤读授权
    frz,         \* 停写 control.freeze_writes 的进度："start"、"inserted"、"done"
    task,        \* 这次动作的 governance.dispatch 任务行 runtime_tasks
    wk,          \* 每个 worker 手里的 [pc, token, outcome]；token 是认领时的 attempt
    delivered,   \* 接收端至少应用过一次这个 effect_key
    posts,       \* 发给接收端的 POST 次数
    badCommit,   \* 记账：有动作在撤权提交之后提交了
    badPost,     \* 记账：有 POST 在撤角色提交之后发出
    staleFinal,  \* 记账：不持有当前租约的 worker 写了任务状态
    postAfterFailed, \* 记账：任务已记为 failed 之后还有 POST 发出（已知缺口，不是承诺）
    writeAfterFreeze, \* 记账：有动作在停写提交之后提交了
    badRead      \* 记账：有读在撤读授权提交之后凭那条授权给出了内容

auth  == <<credActive, roleActive, grantActive>>
ctl   == <<writable, frz>>
recv  == <<delivered, posts>>
ghost == <<badCommit, badPost, staleFinal, postAfterFailed, writeAfterFreeze, badRead>>
vars  == <<lock, auth, ctl, act, rev, task, wk, recv, ghost>>

Init ==
    /\ lock = None
    /\ credActive = TRUE
    /\ roleActive = TRUE
    /\ grantActive = TRUE
    /\ writable = TRUE
    /\ act \in {[pc |-> "lookup", kind |-> k, cred |-> FALSE, role |-> FALSE, gate |-> FALSE, grant |-> FALSE]
                : k \in {"write", "read"}}
    /\ rev \in [pc : {"start"}, kind : {"credential", "role", "grant"}]
    /\ frz = "start"
    /\ task = [state |-> "none", attempt |-> 0, owner |-> None, token |-> 0, live |-> FALSE]
    /\ wk = [w \in Workers |-> Idle]
    /\ delivered = FALSE
    /\ posts = 0
    /\ badCommit = FALSE
    /\ badPost = FALSE
    /\ staleFinal = FALSE
    /\ postAfterFailed = FALSE
    /\ writeAfterFreeze = FALSE
    /\ badRead = FALSE

-----------------------------------------------------------------------------
(* 治理动作：routes.action -> db.transaction -> db.authenticate ->           *)
(* service.execute_action -> finish -> 提交。全程一个事务、一个连接。         *)
(* 一次 world 读（kind = "read"）同样是一个事务：db.transaction ->           *)
(* db.authenticate（取栅栏）-> world_read_policy.reading（load 读策略与读授权）*)
(* -> 读面判级、出投影 -> 提交，提交后才把答复交出去。这里的读只凭一条读授权  *)
(* 看得见它读的内容（调用者在那个域没有指派）。                               *)

\* db.authenticate：按令牌摘要查 gov_credentials，此时还没取栅栏。gate 只给 GateUnderFence 的
\* 变体用：代码在取栅栏之前不读登记。
ActLookup ==
    /\ act.pc = "lookup"
    /\ act' = [act EXCEPT !.pc = IF credActive THEN "fence" ELSE "rejected",
                         !.cred = credActive, !.role = roleActive, !.gate = writable, !.grant = grantActive]
    /\ UNCHANGED <<lock, auth, ctl, rev, task, wk, recv, ghost>>

\* db.acquire_fence：SELECT * FROM gov_scopes ... FOR UPDATE，持有到事务结束。
ActFence ==
    /\ act.pc = "fence"
    /\ lock = None
    /\ lock' = "act"
    /\ act' = [act EXCEPT !.pc = "recheck"]
    /\ UNCHANGED <<auth, ctl, rev, task, wk, recv, ghost>>

\* 等栅栏超过 GOVERNED_LOCK_TIMEOUT_MS：SERVICE_BUSY，什么都没提交。
ActBusy ==
    /\ act.pc = "fence"
    /\ lock \notin {None, "act"}
    /\ act' = [act EXCEPT !.pc = "rejected"]
    /\ UNCHANGED <<lock, auth, ctl, rev, task, wk, recv, ghost>>

\* db.authenticate 重读凭证与主体，_assignments / authorize_domain 读角色分配与激活策略，
\* 协议门（gate_target_action、gate_dependency、resolve_creation、gate_world_action，在 execute_action
\* 的各步里调，authorize 里排在判权之后）读对象绑定、创建策略与支持登记，service.recheck_final_barrier 在返回前再读一次权限（不再读登记）；
\* 都在栅栏内，合成一步。读不到权限就 401/403，登记关了写就 PROTOCOL_WRITE_DISABLED，事务回滚、放栅栏。
\* 读不经协议门；它在这一步装 ReadScope（world_read_policy.load 读 gov_read_grants 与撤销），授权已撤就 404、
\* 什么都不给。
ActRecheck ==
    /\ act.pc = "recheck"
    /\ LET authOk == IF RecheckUnderFence THEN credActive /\ roleActive
                                          ELSE act.cred /\ act.role
           gateOk == act.kind = "read" \/ IF GateUnderFence THEN writable ELSE act.gate
           grantOk == act.kind = "write" \/ IF ReadScopeUnderFence THEN grantActive ELSE act.grant
       IN IF authOk /\ gateOk /\ grantOk
          THEN act' = [act EXCEPT !.pc = "commit", !.grant = (act.kind = "read")] /\ lock' = lock
          ELSE act' = [act EXCEPT !.pc = "rejected"] /\ lock' = None
    /\ UNCHANGED <<auth, ctl, rev, task, wk, recv, ghost>>

\* service.finish：写回执，_enqueue_effects 在同一事务里 enqueue_task；提交后放栅栏。读：提交、放栅栏，交出答复。
ActCommit ==
    /\ act.pc = "commit"
    /\ act' = [act EXCEPT !.pc = "done"]
    /\ lock' = None
    /\ task' = IF act.kind = "write" THEN [task EXCEPT !.state = "queued"] ELSE task
    /\ badCommit' = (badCommit \/ ~(credActive /\ roleActive))
    /\ writeAfterFreeze' = (writeAfterFreeze \/ (act.kind = "write" /\ ~writable))
    /\ badRead' = (badRead \/ (act.grant /\ ~grantActive))
    /\ UNCHANGED <<auth, ctl, rev, wk, recv, badPost, staleFinal, postAfterFailed>>

-----------------------------------------------------------------------------
(* 撤权：control.revoke_credential、rotate_credential、                       *)
(* install_activation_policy、upgrade_world、configure/disable_source_service， *)
(* SQL 函数 gov_claim_credential（0043）、gov_oauth_exchange 与              *)
(* gov_oauth_revoke（0056），world_structure.commit（结构接口与             *)
(* structure-apply），deploy/world-02/change_roles.py，以及动作              *)
(* revoke_assignment（service.py，跑在动作自己的栅栏里），以及撤读授权       *)
(* control.revoke_read（ADR-0029）。它们都先锁 scope 行，再改权限，一起提交。 *)

\* control._advance_epoch / UPDATE gov_scopes SET auth_epoch=auth_epoch+1，或 FOR UPDATE。
RevFence ==
    /\ rev.pc = "start"
    /\ RevokeTakesFence
    /\ lock = None
    /\ lock' = "rev"
    /\ rev' = [rev EXCEPT !.pc = "locked"]
    /\ UNCHANGED <<ctl, auth, act, task, wk, recv, ghost>>

\* 写 revoked_at / active=false / 新策略版本并提交；提交前别的事务看不到（READ COMMITTED）。
RevCommit ==
    /\ \/ rev.pc = "locked"
       \/ rev.pc = "start" /\ ~RevokeTakesFence
    /\ rev' = [rev EXCEPT !.pc = "done"]
    /\ lock' = IF lock = "rev" THEN None ELSE lock
    /\ credActive' = (credActive /\ rev.kind # "credential")
    /\ roleActive' = (roleActive /\ rev.kind # "role")
    /\ grantActive' = (grantActive /\ rev.kind # "grant")
    /\ UNCHANGED <<ctl, act, task, wk, recv, ghost>>

-----------------------------------------------------------------------------
(* 停写：control.freeze_writes。set_registry 关写、install_policy 关建的步骤相同。 *)
(* 三者都只调 _require_scope 不加锁，也不推进 auth_epoch；单事务，提交后 CLI 才返回。 *)
(* 先读当前登记（不锁），再 INSERT 一行 gov_protocol_support_registry（策略是     *)
(* gov_protocol_policies），然后记控制事件，提交。                               *)

\* 第一条 INSERT：外键 scope_id -> gov_scopes 的检查对那一行取 FOR KEY SHARE，持有到提交。
\* 它与栅栏的 FOR UPDATE 冲突：有人持栅栏时等他提交；拿到之后，取栅栏的人等它提交。控制面
\* 连接不设 lock_timeout，一直等。FOR KEY SHARE 与 _advance_epoch 的 UPDATE（FOR NO KEY UPDATE）
\* 并不冲突，模型把停写与撤权也当互斥，只少了两者同时持锁的交错，它们改的东西互不相干。
FrzInsert ==
    /\ frz = "start"
    /\ FreezeWaitsForFence
    /\ lock = None
    /\ lock' = "frz"
    /\ frz' = "inserted"
    /\ UNCHANGED <<auth, writable, act, rev, task, wk, recv, ghost>>

\* 提交：之后取栅栏的事务（READ COMMITTED）读到 can_write=false 的新一行。
FrzCommit ==
    /\ \/ frz = "inserted"
       \/ frz = "start" /\ ~FreezeWaitsForFence
    /\ frz' = "done"
    /\ writable' = FALSE
    /\ lock' = IF lock = "frz" THEN None ELSE lock
    /\ UNCHANGED <<auth, act, rev, task, wk, recv, ghost>>

-----------------------------------------------------------------------------
(* Worker：worker.run_once。认领事务、派发连接（effects.governance_dispatch    *)
(* 自己开的连接）、收尾事务是三个独立事务。                                   *)

\* repository.recover_expired_tasks：租约过期的 in_progress 回 retryable，到上限记 failed。
\* 代码给 retryable 的 available_at 加了按尝试次数的退避（#24）。模型不计时间，放回后 Claim 随时可接上，
\* 比代码宽：代码的交错都在模型里，退避也有上限，弱公平下照样会被再领。
Recover(w) ==
    /\ WorkerRecovers
    /\ wk[w].pc = "idle"
    /\ task.state = "in_progress"
    /\ ~task.live
    /\ task' = [task EXCEPT !.state = IF task.attempt >= MaxAttempts THEN "failed" ELSE "retryable",
                            !.owner = None, !.token = 0]
    /\ UNCHANGED <<ctl, lock, auth, act, rev, wk, recv, ghost>>

Claimable == IF ClaimOnlyOpen THEN {"queued", "retryable"}
                              ELSE {"queued", "retryable", "failed"}

\* repository.claim_task：FOR UPDATE SKIP LOCKED 认领，attempt+1，发新 lease_token。
Claim(w) ==
    /\ wk[w].pc = "idle"
    /\ task.state \in Claimable
    /\ task' = [state |-> "in_progress", attempt |-> task.attempt + 1, owner |-> w,
                token |-> task.attempt + 1, live |-> TRUE]
    /\ wk' = [wk EXCEPT ![w] = [pc |-> "fence", token |-> task.attempt + 1, outcome |-> "none"]]
    /\ UNCHANGED <<ctl, lock, auth, act, rev, recv, ghost>>

\* effects.governance_dispatch：db.acquire_fence 锁 gov_scopes。
Fence(w) ==
    /\ wk[w].pc = "fence"
    /\ lock = None
    /\ lock' = w
    /\ wk' = [wk EXCEPT ![w].pc = "recheck"]
    /\ UNCHANGED <<ctl, auth, act, rev, task, recv, ghost>>

\* 等栅栏超时：OperationalError -> governance_effect_unavailable，可重试。
FenceBusy(w) ==
    /\ wk[w].pc = "fence"
    /\ lock \notin {None, w}
    /\ wk' = [wk EXCEPT ![w].pc = "finalize", ![w].outcome = "retry"]
    /\ UNCHANGED <<ctl, lock, auth, act, rev, task, recv, ghost>>

\* 重查回执的主体是否有效、required_assignment_ids 是否仍有效、对象绑定与 authorize_domain。
\* 不重查凭证：效果跟主体的角色走，不跟提交动作用的那枚凭证走。
Recheck(w) ==
    /\ wk[w].pc = "recheck"
    /\ wk' = IF roleActive \/ ~DispatchRechecksAuthority
               THEN [wk EXCEPT ![w].pc = IF PostUnderFence THEN "post" ELSE "release"]
               ELSE [wk EXCEPT ![w].pc = "release", ![w].outcome = "fatal"]
    /\ UNCHANGED <<ctl, lock, auth, act, rev, task, recv, ghost>>

\* 派发连接的 with 块结束：事务提交，放栅栏。
Release(w) ==
    /\ wk[w].pc = "release"
    /\ lock' = None
    /\ wk' = [wk EXCEPT ![w].pc = IF wk[w].outcome = "none" THEN "post" ELSE "finalize"]
    /\ UNCHANGED <<ctl, auth, act, rev, task, recv, ghost>>

\* 接收端可能的答复：应用了没有，派发端记成什么。
\*   应用 + 2xx 且 effect_key 相符 -> ok；应用了但响应丢了或 5xx -> retry；
\*   应用了但回执不对 -> fatal；没应用就 5xx、连不上 -> retry；401/403/409/4xx -> fatal。
Replies ==
    {[applied |-> TRUE, outcome |-> "ok"], [applied |-> TRUE, outcome |-> "retry"],
     [applied |-> TRUE, outcome |-> "fatal"], [applied |-> FALSE, outcome |-> "retry"],
     [applied |-> FALSE, outcome |-> "fatal"]}
    \cup (IF AckChecked THEN {} ELSE {[applied |-> FALSE, outcome |-> "ok"]})

\* httpx client.post(endpoint, Idempotency-Key=receipt_id:task_id)；接收端按键去重。
Post(w) ==
    /\ wk[w].pc = "post"
    /\ \E r \in Replies :
         /\ delivered' = (delivered \/ r.applied)
         /\ wk' = [wk EXCEPT ![w].pc = IF PostUnderFence THEN "release" ELSE "finalize",
                             ![w].outcome = r.outcome]
    /\ posts' = posts + 1
    /\ badPost' = (badPost \/ ~roleActive)
    /\ postAfterFailed' = (postAfterFailed \/ task.state = "failed")
    /\ UNCHANGED <<ctl, lock, auth, act, rev, task, badCommit, staleFinal, writeAfterFreeze, badRead>>

Holds(w) ==
    /\ task.state = "in_progress"
    /\ task.owner = w
    /\ task.token = wk[w].token
    /\ task.live

\* repository.succeed_task / fail_task：CAS 成功才写；失败是「stale runtime task lease rejected」。
Finalize(w) ==
    /\ wk[w].pc = "finalize"
    /\ LET cas   == IF FinalizeChecksLease THEN Holds(w) ELSE task.state = "in_progress"
           retry == /\ wk[w].outcome = "retry"
                    /\ (wk[w].token < MaxAttempts \/ ~RetryChecksAttempts)
           next  == IF wk[w].outcome = "ok" THEN "succeeded"
                    ELSE IF retry THEN "retryable" ELSE "failed"
       IN /\ task' = IF cas THEN [task EXCEPT !.state = next, !.owner = None,
                                               !.token = 0, !.live = FALSE]
                            ELSE task
          /\ staleFinal' = (staleFinal \/ (cas /\ ~Holds(w)))
    /\ wk' = [wk EXCEPT ![w] = Idle]
    /\ UNCHANGED <<ctl, lock, auth, act, rev, recv, badCommit, badPost, postAfterFailed, writeAfterFreeze, badRead>>

\* 进程退出或连接断开：数据库回滚它没提交的事务，放掉它持有的栅栏。
Crash(w) ==
    /\ wk[w].pc # "idle"
    /\ lock' = IF lock = w THEN None ELSE lock
    /\ wk' = [wk EXCEPT ![w] = Idle]
    /\ UNCHANGED <<ctl, auth, act, rev, task, recv, ghost>>

\* 时间到了 lease_expires_at（RUNTIME_TASK_LEASE_SECONDS，默认 30）；没有续租。模型不计时，
\* 所以租约在任何时刻都可能过期。
Expire ==
    /\ task.state = "in_progress"
    /\ task.live
    /\ task' = [task EXCEPT !.live = FALSE]
    /\ UNCHANGED <<ctl, lock, auth, act, rev, wk, recv, ghost>>

\* 都结束了：动作提交或被拒，撤权、停写都提交了，任务没有或已到终态，worker 都空闲。
Settled ==
    /\ act.pc \in {"done", "rejected"}
    /\ rev.pc = "done"
    /\ frz = "done"
    /\ task.state \in Terminal \cup {"none"}
    /\ \A w \in Workers : wk[w].pc = "idle"
    /\ UNCHANGED vars

Next ==
    \/ ActLookup \/ ActFence \/ ActBusy \/ ActRecheck \/ ActCommit
    \/ RevFence \/ RevCommit
    \/ FrzInsert \/ FrzCommit
    \/ Expire
    \/ \E w \in Workers :
         \/ Recover(w) \/ Claim(w) \/ Fence(w) \/ FenceBusy(w) \/ Recheck(w)
         \/ Release(w) \/ Post(w) \/ Finalize(w) \/ Crash(w)
    \/ Settled

\* 进程不会永远停在半路：动作、撤权、停写、worker 的正常步骤与租约过期都弱公平。
\* 崩溃和等锁超时不要求公平，可以发生也可以不发生。
Fairness ==
    /\ WF_vars(ActLookup \/ ActFence \/ ActRecheck \/ ActCommit)
    /\ WF_vars(RevFence \/ RevCommit)
    /\ WF_vars(FrzInsert \/ FrzCommit)
    /\ WF_vars(Expire)
    /\ \A w \in Workers :
         WF_vars(Recover(w) \/ Claim(w) \/ Fence(w) \/ Recheck(w)
                 \/ Release(w) \/ Post(w) \/ Finalize(w))

Spec == Init /\ [][Next]_vars /\ Fairness

-----------------------------------------------------------------------------
(* 规则                                                                     *)

TypeOK ==
    /\ lock \in {None, "act", "rev", "frz"} \cup Workers
    /\ credActive \in BOOLEAN
    /\ roleActive \in BOOLEAN
    /\ writable \in BOOLEAN
    /\ grantActive \in BOOLEAN
    /\ act \in [pc : {"lookup", "fence", "recheck", "commit", "done", "rejected"}, kind : {"write", "read"},
                cred : BOOLEAN, role : BOOLEAN, gate : BOOLEAN, grant : BOOLEAN]
    /\ rev \in [pc : {"start", "locked", "done"}, kind : {"credential", "role", "grant"}]
    /\ frz \in {"start", "inserted", "done"}
    /\ task \in [state : {"none", "queued", "in_progress", "retryable", "succeeded", "failed"},
                 attempt : Nat, owner : {None} \cup Workers, token : Nat, live : BOOLEAN]
    /\ wk \in [Workers -> [pc : {"idle", "fence", "recheck", "release", "post", "finalize"},
                           token : Nat, outcome : {"none", "ok", "retry", "fatal"}]]
    /\ delivered \in BOOLEAN
    /\ posts \in Nat

\* 撤权提交之后，没有治理动作凭被撤的凭证或角色提交。
NoCommitAfterRevoke == ~badCommit

\* 撤角色提交之后，没有外部效果凭被撤的角色发出。
NoEffectAfterRevoke == ~badPost

\* 停写提交之后，没有治理动作凭停写之前读到的登记提交：freeze-writes 一返回，写门就关死了。
NoWriteAfterFreeze == ~writeAfterFreeze

\* 撤读授权提交之后，没有读再凭它给出内容（同撤指派）：撤销提交前已取到栅栏的在途读按旧授权读完，先于撤销提交。
NoReadAfterRevoke == ~badRead

\* 只有持有当前租约（owner、token 相符且未过期）的 worker 能写任务状态。
OnlyLeaseHolderFinalizes == ~staleFinal

\* 尝试次数不超过 max_attempts，每次尝试至多一次 POST。
AttemptBound == task.attempt <= MaxAttempts /\ posts <= task.attempt

\* 记为 succeeded 的效果，接收端一定应用过（处理反馈时要求相关效果全部 succeeded）。
SucceededMeansDelivered == task.state = "succeeded" => delivered

\* succeeded、failed 是终态，之后不再变。
TerminalIsFinal == [][task.state \in Terminal => task'.state = task.state]_task

\* 入队的效果最终落到终态，不会永远挂着。
EffectSettles == task.state = "queued" ~> task.state \in Terminal

\* 已知缺口，不是代码的承诺：任务已记为 failed 之后，不再有 POST 发出。
NoPostAfterTaskFailed == ~postAfterFailed

\* 只给会让 attempt 无限增长的变体用，保证 TLC 跑得完。
AttemptsInRange == task.attempt <= MaxAttempts + 1

=============================================================================
