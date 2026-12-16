PRAGMA foreign_keys = ON;
CREATE TABLE tenants (tenant_id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','suspended'))) STRICT, WITHOUT ROWID;
CREATE TABLE deployment (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), deployment_id TEXT NOT NULL UNIQUE, instance_id TEXT NOT NULL DEFAULT '',
 auth_mode TEXT NOT NULL DEFAULT 'on' CHECK(auth_mode IN ('on','off')),
 auth_mode_epoch INTEGER NOT NULL DEFAULT 0 CHECK(auth_mode_epoch>=0),
 default_tenant_id TEXT REFERENCES tenants DEFERRABLE INITIALLY DEFERRED,
 schema_version INTEGER NOT NULL CHECK(schema_version=7), store_version INTEGER NOT NULL CHECK(store_version>=0),
 audit_anchor_seq INTEGER NOT NULL DEFAULT 0 CHECK(audit_anchor_seq>=0), audit_anchor_hash TEXT NOT NULL DEFAULT '',
 audit_anchor_version INTEGER NOT NULL DEFAULT 0 CHECK(audit_anchor_version>=0),
 audit_anchor_at_utc TEXT NOT NULL DEFAULT '',
 audit_anchor_rows TEXT NOT NULL DEFAULT '[]', audit_anchor_pins TEXT NOT NULL DEFAULT '[]', audit_anchor_digest TEXT NOT NULL DEFAULT ''
) STRICT;
CREATE TABLE claude_tenant_trust (
 tenant_id TEXT PRIMARY KEY REFERENCES tenants, issuer TEXT, revision INTEGER NOT NULL CHECK(revision>0)
) STRICT, WITHOUT ROWID;
CREATE INDEX claude_tenant_trust_issuer_idx ON claude_tenant_trust(issuer);
CREATE TABLE legacy_imports (
 import_id TEXT PRIMARY KEY CHECK(import_id='1.6'), source_sha256 TEXT NOT NULL CHECK(length(source_sha256)=64),
 imported_at TEXT NOT NULL, archived_at TEXT, activated_at TEXT,
 CHECK(archived_at IS NULL OR archived_at>=imported_at),
 CHECK(activated_at IS NULL OR (archived_at IS NOT NULL AND activated_at>=archived_at))
) STRICT, WITHOUT ROWID;
CREATE TABLE audit_bindings (
 binding_id TEXT PRIMARY KEY CHECK(binding_id='current'), prefix TEXT NOT NULL, restored_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;
CREATE TABLE users (
 user_id TEXT PRIMARY KEY, status TEXT NOT NULL CHECK(status IN ('pending','active','suspended','deleted')),
 email TEXT NOT NULL, email_normalized TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 display_name TEXT CHECK(display_name IS NULL OR (length(display_name) BETWEEN 1 AND 256 AND display_name NOT LIKE '%@%')),
 origin TEXT NOT NULL CHECK(origin IN ('import_1_6','install','oidc','local'))
) STRICT, WITHOUT ROWID;
CREATE TABLE oidc_connections (
 connection_id TEXT PRIMARY KEY, issuer TEXT NOT NULL, client_id TEXT NOT NULL, secret_ref TEXT NOT NULL,
 allowed_email_domains TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','disabled')), UNIQUE(issuer,client_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE oidc_bindings (
 connection_id TEXT NOT NULL REFERENCES oidc_connections, subject TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users,
 status TEXT NOT NULL CHECK(status IN ('active','disabled')), linked_at TEXT NOT NULL, PRIMARY KEY(connection_id,subject)
) STRICT, WITHOUT ROWID;
CREATE TABLE local_credentials (
 user_id TEXT PRIMARY KEY REFERENCES users, password_hash TEXT NOT NULL, totp_secret_enc TEXT NOT NULL,
 recovery_codes_hash TEXT NOT NULL, enrolled_at TEXT NOT NULL,
 last_totp_step INTEGER NOT NULL DEFAULT -1 CHECK(last_totp_step>=-1),
 failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK(failed_attempts>=0), locked_until TEXT
) STRICT, WITHOUT ROWID;
CREATE TABLE local_challenges (
 challenge_id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users,
 operation TEXT NOT NULL CHECK(operation IN ('setup','signin','enroll','replace','password','codes','stepup')),
 sealed_ref TEXT NOT NULL, sealed_sha256 TEXT NOT NULL, secret_hash TEXT NOT NULL UNIQUE,
 failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK(failed_attempts>=0), created_at TEXT NOT NULL, expires_at TEXT NOT NULL, consumed_at TEXT, revoked_at TEXT,
 CHECK(created_at<expires_at), CHECK(consumed_at IS NULL OR (consumed_at>=created_at AND consumed_at<expires_at)),
 CHECK(revoked_at IS NULL OR (revoked_at>=created_at AND consumed_at IS NULL))
) STRICT, WITHOUT ROWID;
CREATE TABLE command_receipts (
 parent_request_id TEXT PRIMARY KEY, tenant_id TEXT REFERENCES tenants, request_digest TEXT NOT NULL,
 actor_kind TEXT NOT NULL, actor_id TEXT NOT NULL, credential_id TEXT NOT NULL, action TEXT NOT NULL,
 target_kind TEXT NOT NULL, target_id TEXT NOT NULL, outcome TEXT NOT NULL, public_result TEXT NOT NULL,
 event_id TEXT NOT NULL, created_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;
CREATE TABLE tenant_members (
 tenant_id TEXT NOT NULL REFERENCES tenants, user_id TEXT NOT NULL REFERENCES users,
 role TEXT NOT NULL CHECK(role IN ('manager','member')), revoked_at TEXT, PRIMARY KEY(tenant_id,user_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE agents (
 agent_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants, name TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
 kind TEXT NOT NULL CHECK(kind IN ('owned','system')), status TEXT NOT NULL CHECK(status IN ('active','suspended','deleted')),
 owner_user_id TEXT, UNIQUE(tenant_id,agent_id), FOREIGN KEY(tenant_id,owner_user_id) REFERENCES tenant_members,
 CHECK((kind='owned' AND owner_user_id IS NOT NULL) OR (kind='system' AND owner_user_id IS NULL))
) STRICT, WITHOUT ROWID;
CREATE TABLE agent_operator_grants (
 agent_id TEXT PRIMARY KEY REFERENCES agents, origin TEXT NOT NULL CHECK(origin IN ('import_1_6','install')),
 created_by TEXT REFERENCES users, revoked_at TEXT
) STRICT, WITHOUT ROWID;
CREATE TABLE credentials (
 credential_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants,
 kind TEXT NOT NULL CHECK(kind IN ('agent','oauth','internal')), principal_kind TEXT NOT NULL CHECK(principal_kind='agent'),
 principal_id TEXT NOT NULL, secret_hash TEXT NOT NULL UNIQUE, not_after TEXT, revoked_at TEXT, description TEXT,
 FOREIGN KEY(tenant_id,principal_id) REFERENCES agents(tenant_id,agent_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE groups (
 group_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','deleted')),
 UNIQUE(tenant_id,group_id), UNIQUE(tenant_id,name)
) STRICT, WITHOUT ROWID;
CREATE TABLE group_members (
 tenant_id TEXT NOT NULL, group_id TEXT NOT NULL, member_kind TEXT NOT NULL CHECK(member_kind='user'), member_id TEXT NOT NULL,
 PRIMARY KEY(group_id,member_kind,member_id), FOREIGN KEY(tenant_id,group_id) REFERENCES groups(tenant_id,group_id),
 FOREIGN KEY(tenant_id,member_id) REFERENCES tenant_members(tenant_id,user_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE projects (
 project_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants, name TEXT NOT NULL,
 UNIQUE(tenant_id,project_id), UNIQUE(tenant_id,name)
) STRICT, WITHOUT ROWID;
CREATE TABLE spaces (
 space_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants, owner_user_id TEXT,
 kind TEXT NOT NULL CHECK(kind IN ('common','personal')), created_at TEXT NOT NULL, retired_at TEXT,
 status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('preparing','active','retiring','retired')), status_changed_at TEXT NOT NULL,
 mesh_bound INTEGER NOT NULL DEFAULT 0 CHECK(mesh_bound IN (0,1)),
 mesh_transition_id TEXT REFERENCES audit_events(event_id) DEFERRABLE INITIALLY DEFERRED,
 mid_file_threshold_bytes INTEGER CHECK(mid_file_threshold_bytes>0),
 mid_archive_enabled INTEGER CHECK(mid_archive_enabled IN (0,1)),
 CHECK(mesh_transition_id IS NULL OR mesh_bound=1),
 CHECK(mesh_bound=0 OR (kind='common' AND status='active')),
 UNIQUE(tenant_id,space_id), UNIQUE(tenant_id,owner_user_id), FOREIGN KEY(tenant_id,owner_user_id) REFERENCES tenant_members,
 CHECK((kind='personal' AND owner_user_id IS NOT NULL) OR (kind='common' AND owner_user_id IS NULL)),
 CHECK(status_changed_at>=created_at), CHECK((status='retired') = (retired_at IS NOT NULL)),
 CHECK(retired_at IS NULL OR retired_at=status_changed_at)
) STRICT, WITHOUT ROWID;
CREATE TABLE space_maintenance (
 tenant_id TEXT NOT NULL, space_id TEXT NOT NULL, paused_at TEXT NOT NULL, paused_by TEXT NOT NULL, reason TEXT NOT NULL,
 operation_id TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('background','all','cutover')), paused_seq INTEGER NOT NULL CHECK(paused_seq>0),
 PRIMARY KEY(tenant_id,space_id), FOREIGN KEY(tenant_id,space_id) REFERENCES spaces(tenant_id,space_id),
 FOREIGN KEY(tenant_id,paused_by) REFERENCES agents(tenant_id,agent_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE tenant_maintenance (
 tenant_id TEXT PRIMARY KEY REFERENCES tenants, paused_at TEXT NOT NULL, paused_by TEXT NOT NULL, reason TEXT NOT NULL,
 operation_id TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('background','all','cutover')), paused_seq INTEGER NOT NULL CHECK(paused_seq>0),
 FOREIGN KEY(tenant_id,paused_by) REFERENCES agents(tenant_id,agent_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE consolidation_consents (
 tenant_id TEXT NOT NULL, space_id TEXT NOT NULL, space_incarnation TEXT NOT NULL,
 user_id TEXT NOT NULL, authorization_id TEXT NOT NULL UNIQUE, threshold INTEGER CHECK(threshold>=0),
 granted_at TEXT NOT NULL, revoked_at TEXT, PRIMARY KEY(tenant_id,space_id,space_incarnation),
 FOREIGN KEY(tenant_id,space_id) REFERENCES spaces(tenant_id,space_id),
 FOREIGN KEY(tenant_id,user_id) REFERENCES tenant_members(tenant_id,user_id),
 CHECK(revoked_at IS NULL OR revoked_at>=granted_at)
) STRICT, WITHOUT ROWID;
CREATE TABLE space_bindings (
 space_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, project_id TEXT NOT NULL, binding_id TEXT NOT NULL UNIQUE,
 FOREIGN KEY(tenant_id,space_id) REFERENCES spaces(tenant_id,space_id), FOREIGN KEY(tenant_id,project_id) REFERENCES projects(tenant_id,project_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE grants (
 grant_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants,
 subject_kind TEXT NOT NULL CHECK(subject_kind IN ('user','agent','group')), subject_id TEXT NOT NULL,
 scope_kind TEXT NOT NULL CHECK(scope_kind IN ('space','project','group')), scope_id TEXT NOT NULL,
 level TEXT NOT NULL CHECK(level IN ('read','write','manage')), created_by TEXT REFERENCES users, revoked_at TEXT,
 UNIQUE(tenant_id,subject_kind,subject_id,scope_kind,scope_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE operator_grants (
 user_id TEXT PRIMARY KEY REFERENCES users, created_by TEXT REFERENCES users, revoked_at TEXT
) STRICT, WITHOUT ROWID;
CREATE TABLE browser_sessions (
 session_id TEXT PRIMARY KEY, tenant_id TEXT, user_id TEXT NOT NULL REFERENCES users, cookie_hash TEXT NOT NULL UNIQUE,
 csrf_hash TEXT NOT NULL, connection_id TEXT REFERENCES oidc_connections, subject TEXT,
 auth_profile TEXT NOT NULL CHECK(auth_profile IN ('local','strict','standard')),
 authentication_at TEXT NOT NULL, issued_at TEXT NOT NULL, expires_at TEXT NOT NULL, original_not_after TEXT NOT NULL,
 updated_at TEXT NOT NULL, revoked_at TEXT, parent_session_id TEXT REFERENCES browser_sessions,
 operator_sign_in_required INTEGER NOT NULL DEFAULT 0 CHECK(operator_sign_in_required IN (0,1)),
 FOREIGN KEY(tenant_id,user_id) REFERENCES tenant_members, FOREIGN KEY(connection_id,subject) REFERENCES oidc_bindings,
 CHECK(expires_at<=original_not_after), CHECK((connection_id IS NULL)=(subject IS NULL)),
 CHECK((connection_id IS NULL)=(auth_profile='local'))
) STRICT, WITHOUT ROWID;
CREATE TABLE oidc_challenges (
 challenge_id TEXT PRIMARY KEY, connection_id TEXT NOT NULL REFERENCES oidc_connections,
 state_hash TEXT NOT NULL UNIQUE, nonce_hash TEXT NOT NULL, browser_hash TEXT NOT NULL,
 code_verifier_hash TEXT NOT NULL, sealed_ref TEXT NOT NULL, sealed_sha256 TEXT NOT NULL,
 issuer TEXT NOT NULL, redirect_uri TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
 consumed_at TEXT, revoked_at TEXT, resulting_session_id TEXT REFERENCES browser_sessions,
 CHECK(created_at<expires_at), CHECK((consumed_at IS NULL)=(resulting_session_id IS NULL)),
 CHECK(consumed_at IS NULL OR (consumed_at>=created_at AND consumed_at<expires_at)),
 CHECK(consumed_at IS NULL OR revoked_at IS NULL), CHECK(revoked_at IS NULL OR revoked_at>=created_at)
) STRICT, WITHOUT ROWID;
CREATE TABLE oauth_clients (
 client_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants, protocol_client_id TEXT NOT NULL,
 client_kind TEXT NOT NULL CHECK(client_kind IN ('native_public','web_public')), registration_mode TEXT NOT NULL CHECK(registration_mode IN ('static','cimd')),
 redirect_uris TEXT NOT NULL, scope TEXT NOT NULL, resource_uri TEXT NOT NULL, policy_sha256 TEXT NOT NULL,
 metadata_sha256 TEXT, revision INTEGER NOT NULL CHECK(revision>0), status TEXT NOT NULL CHECK(status IN ('active','disabled')),
 UNIQUE(tenant_id,client_id), UNIQUE(tenant_id,protocol_client_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE oauth_grants (
 grant_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, client_id TEXT NOT NULL, user_id TEXT NOT NULL, agent_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('code','family','refresh')), secret_hash TEXT UNIQUE, session_id TEXT REFERENCES browser_sessions,
 family_id TEXT REFERENCES oauth_grants, parent_id TEXT REFERENCES oauth_grants, replacement_id TEXT REFERENCES oauth_grants,
 redirect_uri TEXT NOT NULL, code_challenge TEXT, scope TEXT NOT NULL, resource_uri TEXT NOT NULL,
 issuer TEXT NOT NULL, audience TEXT NOT NULL, protocol_client_id TEXT NOT NULL, policy_sha256 TEXT NOT NULL,
 client_revision INTEGER NOT NULL, issued_at TEXT NOT NULL, expires_at TEXT NOT NULL, original_not_after TEXT NOT NULL,
 consumed_at TEXT, revoked_at TEXT, resulting_credential_id TEXT REFERENCES credentials,
 FOREIGN KEY(tenant_id,client_id) REFERENCES oauth_clients(tenant_id,client_id),
 FOREIGN KEY(tenant_id,user_id) REFERENCES tenant_members, FOREIGN KEY(tenant_id,agent_id) REFERENCES agents(tenant_id,agent_id),
 CHECK(expires_at<=original_not_after)
) STRICT, WITHOUT ROWID;
CREATE TABLE claude_verified_emails (
 user_id TEXT PRIMARY KEY REFERENCES users, email_normalized TEXT NOT NULL,
 connection_id TEXT NOT NULL, subject TEXT NOT NULL,
 FOREIGN KEY(connection_id,subject) REFERENCES oidc_bindings
) STRICT, WITHOUT ROWID;
CREATE INDEX claude_email_lookup_idx ON users(LOWER(email_normalized));
CREATE TABLE claude_agent_bindings (
 tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, agent_id TEXT NOT NULL, agent_revision INTEGER NOT NULL CHECK(agent_revision>0),
 revision INTEGER NOT NULL CHECK(revision>0), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
 PRIMARY KEY(tenant_id,user_id), FOREIGN KEY(tenant_id,user_id) REFERENCES tenant_members,
 FOREIGN KEY(tenant_id,agent_id) REFERENCES agents(tenant_id,agent_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE claude_replays (
 replay_digest TEXT PRIMARY KEY CHECK(length(replay_digest)=64), expires_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;
CREATE INDEX claude_replays_expiry_idx ON claude_replays(expires_at);
CREATE TABLE claude_access (
 credential_id TEXT PRIMARY KEY REFERENCES credentials, tenant_id TEXT NOT NULL REFERENCES tenants,
 user_id TEXT NOT NULL, agent_id TEXT NOT NULL, client_id TEXT NOT NULL REFERENCES oauth_clients,
 client_revision INTEGER NOT NULL, binding_revision INTEGER NOT NULL, trust_revision INTEGER NOT NULL,
 issuer TEXT NOT NULL, resource_uri TEXT NOT NULL, scope TEXT NOT NULL, issued_at TEXT NOT NULL, expires_at TEXT NOT NULL,
 FOREIGN KEY(tenant_id,user_id) REFERENCES tenant_members, FOREIGN KEY(tenant_id,agent_id) REFERENCES agents(tenant_id,agent_id),
 CHECK(issued_at<expires_at)
) STRICT, WITHOUT ROWID;
CREATE INDEX claude_access_expiry_idx ON claude_access(expires_at);
CREATE INDEX claude_access_agent_idx ON claude_access(tenant_id,agent_id,expires_at);
CREATE TABLE claude_provisioned_users (
 user_id TEXT PRIMARY KEY REFERENCES users, tenant_id TEXT NOT NULL, issuer TEXT NOT NULL, subject TEXT NOT NULL,
 email_normalized TEXT NOT NULL, UNIQUE(issuer,subject), FOREIGN KEY(tenant_id,user_id) REFERENCES tenant_members
) STRICT, WITHOUT ROWID;
CREATE TABLE claude_tenant_domains (
 tenant_id TEXT PRIMARY KEY REFERENCES tenants, allowed_email_domains TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0)
) STRICT, WITHOUT ROWID;
CREATE TABLE oauth_dcr_profiles (
 tenant_id TEXT PRIMARY KEY REFERENCES tenants, clients TEXT NOT NULL CHECK(length(clients)<=16384),
 revision INTEGER NOT NULL CHECK(revision>0)
) STRICT, WITHOUT ROWID;
CREATE TABLE space_auto_consolidation (
 tenant_id TEXT NOT NULL, space_id TEXT NOT NULL, space_incarnation TEXT NOT NULL,
 threshold INTEGER NOT NULL CHECK(threshold>=0), updated_at TEXT NOT NULL, PRIMARY KEY(tenant_id,space_id),
 FOREIGN KEY(tenant_id,space_id) REFERENCES spaces(tenant_id,space_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE publications (
 publication_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, source_space_id TEXT NOT NULL, owner_user_id TEXT NOT NULL,
 author_agent_id TEXT NOT NULL, destination_space_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
 state TEXT NOT NULL CHECK(state IN ('draft','source_confirmed','submitted','approved','rejected','cancelled','applying','completed','recovery_required')),
 record_version INTEGER NOT NULL CHECK(record_version>0), confirmed_by TEXT REFERENCES users, submitted_at TEXT, approved_by TEXT REFERENCES users,
 receipt_event_id TEXT UNIQUE REFERENCES audit_events(event_id) DEFERRABLE INITIALLY DEFERRED,
 UNIQUE(tenant_id,publication_id), FOREIGN KEY(tenant_id,owner_user_id) REFERENCES tenant_members,
 FOREIGN KEY(tenant_id,source_space_id) REFERENCES spaces(tenant_id,space_id), FOREIGN KEY(tenant_id,destination_space_id) REFERENCES spaces(tenant_id,space_id),
 FOREIGN KEY(tenant_id,author_agent_id) REFERENCES agents(tenant_id,agent_id),
 FOREIGN KEY(tenant_id,publication_id,revision,destination_space_id) REFERENCES publication_revisions(tenant_id,publication_id,revision,destination_space_id) DEFERRABLE INITIALLY DEFERRED
) STRICT, WITHOUT ROWID;
CREATE TABLE publication_revisions (
 publication_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0), tenant_id TEXT NOT NULL,
 payload_sha256 TEXT NOT NULL, snapshot_ref TEXT NOT NULL UNIQUE, destination_space_id TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(publication_id,revision), UNIQUE(tenant_id,publication_id,revision,destination_space_id),
 FOREIGN KEY(tenant_id,publication_id) REFERENCES publications(tenant_id,publication_id),
 FOREIGN KEY(tenant_id,destination_space_id) REFERENCES spaces(tenant_id,space_id)
) STRICT, WITHOUT ROWID;
CREATE TABLE core_lease (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), instance_id TEXT NOT NULL,
 term INTEGER NOT NULL CHECK(term>0), lease_until TEXT NOT NULL, not_before TEXT NOT NULL
) STRICT, WITHOUT ROWID;
CREATE TABLE worker_lease (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), worker_id TEXT NOT NULL,
 term INTEGER NOT NULL CHECK(term>0), lease_until TEXT NOT NULL, not_before TEXT NOT NULL, last_clock_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;
CREATE TABLE jobs (
 job_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, kind TEXT NOT NULL, space_id TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed','dead_letter')), lease_owner TEXT, lease_until TEXT,
 attempts INTEGER NOT NULL CHECK(attempts>=0), lease_term INTEGER NOT NULL CHECK(lease_term>=0), enqueue_seq INTEGER NOT NULL UNIQUE CHECK(enqueue_seq>0), payload TEXT NOT NULL, FOREIGN KEY(tenant_id,space_id) REFERENCES spaces(tenant_id,space_id)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX jobs_one_running_per_space ON jobs(space_id) WHERE state='running';
CREATE INDEX jobs_space_fifo ON jobs(tenant_id,space_id,enqueue_seq);
CREATE INDEX jobs_space_active ON jobs(tenant_id,space_id,state) WHERE state IN ('queued','running');
CREATE TABLE audit_events (
 seq INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, at_utc TEXT NOT NULL, actor_kind TEXT NOT NULL, actor_id TEXT NOT NULL,
 credential_kind TEXT NOT NULL, credential_id TEXT NOT NULL, action TEXT NOT NULL, target_kind TEXT NOT NULL, target_id TEXT NOT NULL,
 outcome TEXT NOT NULL, detail TEXT NOT NULL, row_changes TEXT NOT NULL, before_digest TEXT NOT NULL, after_digest TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL UNIQUE
) STRICT;
CREATE INDEX audit_events_at_utc_idx ON audit_events(at_utc);
CREATE INDEX audit_events_actor_at_utc_idx ON audit_events(actor_id,at_utc);
CREATE INDEX audit_events_target_at_utc_idx ON audit_events(target_kind,target_id,at_utc);
