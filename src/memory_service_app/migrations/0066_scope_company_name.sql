-- A27: people see the company's name, not the internal tenant_id, on the
-- login page's "选公司" and in world_get_connection. The name is scope
-- metadata kept by the control plane (tkos-governed-control set-company-name),
-- read before any credential exists; tenant_id and company_id are unchanged
-- and stay the identifiers. NULL means not set yet: callers show tenant_id.
ALTER TABLE gov_scopes ADD COLUMN company_name text,
    ADD CONSTRAINT ck_gov_scope_company_name CHECK (company_name IS NULL OR (
        company_name = btrim(company_name) AND length(company_name) BETWEEN 1 AND 200));

-- 0065's ticket, with each scope's company_name beside its tenant_id.
CREATE OR REPLACE FUNCTION gov_login_issue_ticket(p_account_id uuid, p_ticket_digest text) RETURNS jsonb
LANGUAGE plpgsql SET search_path=pg_catalog,public,pg_temp AS $$
DECLARE v_now timestamptz := clock_timestamp(); v_link record; v_scopes jsonb := '[]'::jsonb;
        v_scope record; v_name text;
BEGIN
    FOR v_link IN SELECT * FROM public.gov_login_account_principals WHERE account_id=p_account_id
                  ORDER BY linked_at LOOP
        IF public.gov_login_person_ok(v_link.scope_id, v_link.principal_id) THEN
            SELECT tenant_id, company_name INTO v_scope FROM public.gov_scopes WHERE scope_id=v_link.scope_id;
            SELECT display_name INTO v_name FROM public.gov_principals
                WHERE scope_id=v_link.scope_id AND principal_id=v_link.principal_id;
            v_scopes := v_scopes || jsonb_build_object('scope_id',v_link.scope_id,'tenant_id',v_scope.tenant_id,
                                                       'company_name',v_scope.company_name,
                                                       'display_name',v_name,'access_level',v_link.access_level);
        END IF;
    END LOOP;
    PERFORM public.gov_login_open(NULL);
    DELETE FROM public.gov_login_tickets WHERE expires_at < v_now-interval '1 day';
    INSERT INTO public.gov_login_tickets(ticket_digest,account_id,expires_at)
        VALUES (p_ticket_digest,p_account_id,v_now+interval '10 minutes');
    RETURN jsonb_build_object('scopes',v_scopes);
END
$$;
REVOKE ALL ON FUNCTION gov_login_issue_ticket(uuid,text) FROM PUBLIC;
