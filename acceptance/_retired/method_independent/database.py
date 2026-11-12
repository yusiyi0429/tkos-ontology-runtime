"""Frozen constants of the 2026-09-11 Method acceptance run.

Creating and upgrading an isolated acceptance database, the application grants and the
base commit are done by ``acceptance/isolated_db/database.py``. The original create/upgrade
helpers here pinned 54350 and exact migration lists, so they were removed. Imports do no work.
"""
from __future__ import annotations

from acceptance.isolated_db.database import BASE_COMMIT

# The 2026-09-11 lists; only the frozen gates.py still reads them.
MUTABLE_A1 = {'gov_scopes', 'gov_principals', 'gov_credentials', 'gov_role_assignments',
              'gov_objects', 'gov_feedback_state', 'gov_work_item_state',
              'gov_formation_round_state', 'gov_round_formal_submissions'}
CONTROL = {'gov_method_profile_revisions', 'gov_protocol_policies',
           'gov_protocol_support_registry', 'gov_protocol_control_events'}
BASE_MUTABLE = {'gov_execution_state', 'gov_a3_work_item_state'}
METHOD_MUTABLE = {'gov_method_state', 'gov_method_strategy_heads', 'gov_method_runs'}
METHOD_TABLES = METHOD_MUTABLE | {
    'gov_method_reviews', 'gov_method_impacts', 'gov_method_run_attempts',
    'gov_method_run_members', 'gov_method_agent_bindings',
}
