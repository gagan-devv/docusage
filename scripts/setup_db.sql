CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Users & Authentication
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    clerk_id VARCHAR(255) UNIQUE,
    email VARCHAR(255) NOT NULL UNIQUE,
    name VARCHAR(255) NOT NULL,
    title VARCHAR(255),
    department VARCHAR(255),
    phone VARCHAR(50),
    bio TEXT,
    jurisdictions JSONB DEFAULT '[]'::jsonb,
    timezone VARCHAR(100) DEFAULT 'UTC',
    preferences JSONB DEFAULT '{}'::jsonb,
    avatar_url TEXT,
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT NOW()
);

ALTER TABLE users ADD COLUMN IF NOT EXISTS clerk_id VARCHAR(255) UNIQUE;

-- 2. Organizations & Multi-tenancy
CREATE TABLE IF NOT EXISTS organizations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) NOT NULL UNIQUE,
    owner_id UUID REFERENCES users(id),
    is_personal BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT NOW()
);

ALTER TABLE organizations ADD COLUMN IF NOT EXISTS is_personal BOOLEAN NOT NULL DEFAULT FALSE;

-- 3. Dynamic Organization Roles with Priority Rankings (1-100)
CREATE TABLE IF NOT EXISTS organization_roles (
    id SERIAL PRIMARY KEY,
    org_id UUID REFERENCES organizations(id) ON DELETE CASCADE,
    role_name VARCHAR(100) NOT NULL,
    priority INT NOT NULL CHECK (priority >= 1 AND priority <= 100),
    description TEXT,
    is_admin BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT NOW(),
    UNIQUE(org_id, role_name)
);

-- 4. Organization Membership with Priority Linkage
CREATE TABLE IF NOT EXISTS organization_members (
    id SERIAL PRIMARY KEY,
    org_id UUID REFERENCES organizations(id) ON DELETE CASCADE,
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    role_id INT REFERENCES organization_roles(id) ON DELETE RESTRICT,
    custom_priority_override INT CHECK (custom_priority_override >= 1 AND custom_priority_override <= 100),
    joined_at TIMESTAMP DEFAULT NOW(),
    UNIQUE(org_id, user_id)
);

-- 5. Contracts with Organization and Creator Context
CREATE TABLE IF NOT EXISTS contracts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(255) NOT NULL,
    file_path VARCHAR(255) NOT NULL,
    metadata JSONB,
    org_id UUID REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    access_scope VARCHAR(20) DEFAULT 'seniority',
    ingestion_status VARCHAR(32) NOT NULL DEFAULT 'pending',
    task_id VARCHAR(128),
    created_at TIMESTAMP DEFAULT NOW()
);

ALTER TABLE contracts ADD COLUMN IF NOT EXISTS org_id UUID REFERENCES organizations(id) ON DELETE CASCADE;
ALTER TABLE contracts ADD COLUMN IF NOT EXISTS created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL;
ALTER TABLE contracts ADD COLUMN IF NOT EXISTS access_scope VARCHAR(20) DEFAULT 'seniority';
ALTER TABLE contracts ADD COLUMN IF NOT EXISTS ingestion_status VARCHAR(32) NOT NULL DEFAULT 'pending';
ALTER TABLE contracts ADD COLUMN IF NOT EXISTS task_id VARCHAR(128);

-- 6. Granular Contract Access Grants (Explicit Senior-to-Junior Overrides)
CREATE TABLE IF NOT EXISTS contract_access_grants (
    id SERIAL PRIMARY KEY,
    contract_id UUID REFERENCES contracts(id) ON DELETE CASCADE,
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    granted_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    permission_level VARCHAR(20) DEFAULT 'view' CHECK (permission_level IN ('view', 'edit', 'admin')),
    expires_at TIMESTAMPTZ NULL,
    granted_at TIMESTAMP DEFAULT NOW(),
    UNIQUE(contract_id, user_id)
);

-- 7. Organization Invitations (Shareable Link & Email-Matched Pending Invites)
CREATE TABLE IF NOT EXISTS organization_invitations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    email VARCHAR(255) NOT NULL,
    role_id INT NOT NULL REFERENCES organization_roles(id) ON DELETE CASCADE,
    custom_priority_override INT CHECK (custom_priority_override >= 1 AND custom_priority_override <= 100),
    token_hash VARCHAR(64) NOT NULL UNIQUE,
    invited_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'revoked')),
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_org_invitations_email ON organization_invitations(LOWER(email));
CREATE INDEX IF NOT EXISTS idx_org_invitations_org_id ON organization_invitations(org_id);

DROP TABLE IF EXISTS refresh_tokens CASCADE;
DROP TABLE IF EXISTS auth_otp_codes CASCADE;

-- 9. Parent Documents (Hierarchical Contract Sections for MultiVectorRetriever)
CREATE TABLE IF NOT EXISTS parent_documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    contract_id UUID REFERENCES contracts(id) ON DELETE CASCADE,
    section_header VARCHAR(500) NOT NULL,
    clause_type VARCHAR(100) DEFAULT 'Section',
    text TEXT NOT NULL,
    embedding vector(768),
    embedding_model VARCHAR(255),
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMP DEFAULT NOW()
);

ALTER TABLE parent_documents ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(255);
CREATE INDEX IF NOT EXISTS idx_parent_documents_contract_id ON parent_documents(contract_id);
CREATE INDEX IF NOT EXISTS idx_parent_documents_embedding_model ON parent_documents(embedding_model);
CREATE INDEX IF NOT EXISTS idx_parent_documents_embedding ON parent_documents USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100);

-- 10. Document Clauses (Child Chunks)
CREATE TABLE IF NOT EXISTS clauses (
    id SERIAL PRIMARY KEY,
    contract_id UUID REFERENCES contracts(id) ON DELETE CASCADE,
    parent_document_id UUID REFERENCES parent_documents(id) ON DELETE SET NULL,
    text TEXT NOT NULL,
    clause_type VARCHAR(100),
    entities JSONB,
    embedding vector(768),
    embedding_model VARCHAR(255)
);

ALTER TABLE clauses ADD COLUMN IF NOT EXISTS parent_document_id UUID REFERENCES parent_documents(id) ON DELETE SET NULL;
ALTER TABLE clauses ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(255);
CREATE INDEX IF NOT EXISTS idx_clauses_parent_doc_id ON clauses(parent_document_id);
CREATE INDEX IF NOT EXISTS idx_clauses_embedding_model ON clauses(embedding_model);
-- HNSW index supports cosine similarity search even on empty tables without ivfflat training rows
CREATE INDEX IF NOT EXISTS idx_clauses_embedding ON clauses USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS policies (
    id SERIAL PRIMARY KEY,
    org_id UUID REFERENCES organizations(id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL,
    rules JSONB,
    UNIQUE(org_id, name)
);

ALTER TABLE policies ADD COLUMN IF NOT EXISTS org_id UUID REFERENCES organizations(id) ON DELETE CASCADE;

CREATE TABLE IF NOT EXISTS evals (
    id SERIAL PRIMARY KEY,
    contract_id UUID REFERENCES contracts(id) ON DELETE CASCADE,
    metric_name VARCHAR(100) NOT NULL,
    value FLOAT NOT NULL,
    timestamp TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_settings (
    id SERIAL PRIMARY KEY,
    org_id UUID REFERENCES organizations(id) ON DELETE CASCADE,
    provider VARCHAR(50) NOT NULL,
    selected_llm VARCHAR(100) NOT NULL,
    selected_embedding VARCHAR(100) NOT NULL,
    encrypted_api_key TEXT,
    ollama_base_url VARCHAR(255) DEFAULT 'http://localhost:11434',
    is_active BOOLEAN DEFAULT TRUE,
    updated_at TIMESTAMP DEFAULT NOW(),
    UNIQUE(org_id, provider)
);

ALTER TABLE user_settings ADD COLUMN IF NOT EXISTS org_id UUID REFERENCES organizations(id) ON DELETE CASCADE;
ALTER TABLE user_settings DROP CONSTRAINT IF EXISTS user_settings_provider_key;

-- 11. Contract Analysis Threads (LangGraph / Policy Analysis State)
CREATE TABLE IF NOT EXISTS contract_analysis_threads (
    thread_id VARCHAR(128) PRIMARY KEY,
    contract_id UUID NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    policy_id INT NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    status VARCHAR(50) NOT NULL DEFAULT 'started',
    last_result JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_analysis_threads_contract ON contract_analysis_threads(contract_id);

-- Seed default enterprise policies if not present
INSERT INTO policies (name, rules)
SELECT
    'Corporate Commercial MSA Policy',
    '[
        {"name": "Limitation of Liability Cap", "query": "limitation of liability cap aggregate liability", "threshold": 0.8},
        {"name": "Governing Law (New York)", "query": "governing law jurisdiction New York", "threshold": 0.85},
        {"name": "Mutual Indemnification", "query": "indemnify hold harmless mutual third party claims", "threshold": 0.75}
    ]'::jsonb
WHERE NOT EXISTS (SELECT 1 FROM policies WHERE name = 'Corporate Commercial MSA Policy');

INSERT INTO policies (name, rules)
SELECT
    'Institutional MoU & Event Policy',
    '[
        {"name": "Governing Law (India / Gwalior)", "query": "governing law jurisdiction dispute resolution India Gwalior Madhya Pradesh", "threshold": 0.8},
        {"name": "Force Majeure Rescheduling", "query": "force majeure act of God rescheduling performance advance refund", "threshold": 0.8},
        {"name": "Cancellation & Logistics Reimbursement", "query": "cancellation unspent advances logistics non-recoverable refund", "threshold": 0.75},
        {"name": "Authorized Signatories", "query": "authorized signatory Director President SAC Cultural Associate Dean", "threshold": 0.7}
    ]'::jsonb
WHERE NOT EXISTS (SELECT 1 FROM policies WHERE name = 'Institutional MoU & Event Policy');

INSERT INTO policies (name, rules)
SELECT
    'Budget & Financial Allocation Policy',
    '[
        {"name": "Advance Disbursement Cap (<= 70%)", "query": "advance payment percentage 70% booking confirm arrangements", "threshold": 0.8},
        {"name": "Itemized Expenditure Breakdown", "query": "item description amount budget allocation production banners decor sound", "threshold": 0.8},
        {"name": "Post-Event Documentation & Bills", "query": "expenses documented bills submitted post-event account reconciliation", "threshold": 0.75},
        {"name": "Dean & Faculty Approval", "query": "approval support FiC Dean Student Affairs Associate Dean SAC", "threshold": 0.75}
    ]'::jsonb
WHERE NOT EXISTS (SELECT 1 FROM policies WHERE name = 'Budget & Financial Allocation Policy');

INSERT INTO policies (name, rules)
SELECT
    'NDA & Bilateral Confidentiality Policy',
    '[
        {"name": "Definition of Confidential Information", "query": "confidential information trade secrets proprietary technical commercial", "threshold": 0.8},
        {"name": "Non-Disclosure & Standard of Care", "query": "non-disclosure reasonable care protect third party unauthorized access", "threshold": 0.8},
        {"name": "Term & Survival Duration", "query": "term of agreement years survival obligation return destroy materials", "threshold": 0.75}
    ]'::jsonb
WHERE NOT EXISTS (SELECT 1 FROM policies WHERE name = 'NDA & Bilateral Confidentiality Policy');