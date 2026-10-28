-- #281: preserve the applied Task-workflow history while adding the finite personal request type.
ALTER TABLE gov_world_app_work_items DROP CONSTRAINT gov_world_app_work_items_kind_check;
ALTER TABLE gov_world_app_work_items ADD CONSTRAINT gov_world_app_work_items_kind_check
    CHECK (kind IN ('pending', 'task_request', 'personal_request'));
