-- 0062: 事件表上另外两个 btree 索引（需求 A5 的第二步，与 0061 同一个病因）。
--
-- 应用角色下 jsonb 运算符推不到 RLS 条件下面（见 0061），但 uuid、text 的等值可以。取对象时每个对象还要做两类查询，
-- 现在同样是「按 scope 扫全部事件再逐行过滤」：
--   * 按事件种类找：委托的登记与撤销（delegations_in_force，每读一个对象查一遍）、生效的复盘确认、门事件、问题事件；
--   * 按被取代的事件找：取事件时列出更正、撤回它的事件，以及判断复盘确认有没有被撤回的 NOT EXISTS。
-- 只加索引，不改表、不改数据、不改授权。事件表追加写入，两个索引随插入维护。
CREATE INDEX ix_gov_world_events_scope_kind ON gov_world_events (scope_id, kind);
CREATE INDEX ix_gov_world_events_supersedes ON gov_world_events (scope_id, supersedes_event_id)
    WHERE supersedes_event_id IS NOT NULL;
