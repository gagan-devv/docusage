export interface Contract {
  id: string | number;
  name: string;
  file_path: string;
  metadata: Record<string, any>;
  created_at: string;
  org_id?: string;
  created_by_user_id?: string;
  access_scope?: string;
  ingestion_status?: string;
  task_id?: string | null;
}

export interface PolicyRule {
  name: string;
  query: string;
  threshold?: number;
}

export interface Policy {
  id: number;
  name: string;
  rules: PolicyRule[];
}

export interface EvalItem {
  id: number;
  contract_id: string | number;
  metric_name: string;
  value: number;
  timestamp: string;
}

export interface RuleMatch {
  satisfied: boolean;
  evidence: string | null;
}

export interface ContractClause {
  id: number;
  contract_id: string | number;
  text: string;
  clause_type?: string;
  entities?: Record<string, any>;
  page_number?: number;
  section_header?: string;
  parent_document_id?: string;
}

export interface CRAGCitation {
  chunk_id?: string | number | null;
  chunk_index: number;
  exact_quote: string;
  section_reference?: string;
  relevance_score?: number;
}

export interface CRAGFinding {
  rule_name: string;
  status:
    | "SATISFIED"
    | "DEVIATION"
    | "MISSING_COVENANT"
    | "NOT_APPLICABLE"
    | "WAIVED_BY_COUNSEL"
    | "AUDIT_ERROR"
    | "UNVERIFIED_COVENANT";
  confidence_score: number;
  retrieval_grade: "CORRECT" | "AMBIGUOUS" | "INCORRECT";
  citations: CRAGCitation[];
  rationale: string;
  suggested_redline?: string | null;
}

export interface ClauseHighlight {
  id: string;
  section: string;
  text: string;
  type: "DEVIATION" | "SATISFIED" | "MISSING_COVENANT" | "INFO";
  ruleName: string;
  similarity?: number;
  confidence?: number;
  exactQuote?: string;
  suggestedRedline?: string | null;
  rationale?: string;
}

export interface GraphDeviation {
  rule: string;
  risk: "HIGH" | "MEDIUM" | "LOW";
  reason: string;
  status?: string;
  confidence_score?: number;
  citations?: CRAGCitation[];
  suggested_redline?: string | null;
}

export interface GraphState {
  contract_id: string | number;
  policy_id: number;
  thread_id: string;
  rules: PolicyRule[];
  retrieved_clauses: Record<string, string[]>;
  crag_findings?: CRAGFinding[];
  citations?: CRAGCitation[];
  deviations: GraphDeviation[];
  risk_score: number;
  status: string;
  human_action?: "approve" | "reject" | "revise" | null;
  human_feedback?: string | null;
  iteration_count: number;
  max_iterations: number;
}

export interface AnalysisSession {
  thread_id: string;
  is_interrupted: boolean;
  next_step: string[];
  state: GraphState;
}

export interface ModelProvider {
  id: string;
  name: string;
  requires_api_key: boolean;
  llm_models: string[];
  embedding_models: string[];
}

export interface UserSetting {
  id: number;
  provider: string;
  selected_llm: string;
  selected_embedding: string;
  api_key_masked?: string;
  has_api_key: boolean;
  ollama_base_url?: string;
  is_active: boolean;
  updated_at?: string | null;
}

export interface OllamaModelTag {
  name: string;
  size?: number;
  digest?: string;
}

export interface AuthUser {
  id: string;
  email: string;
  name: string;
  org_id: string;
  role: string;
  priority: number;
  is_admin: boolean;
}

export interface AuthResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: AuthUser;
}

export interface OrgRole {
  id: number;
  role_name: string;
  priority: number;
  description?: string;
  is_admin: boolean;
  created_at?: string;
}

export interface OrgMember {
  user_id: string;
  name: string;
  email: string;
  role_id: number;
  role_name: string;
  priority: number;
  custom_priority_override?: number | null;
  is_admin: boolean;
  joined_at?: string;
}

export interface AccessGrant {
  id: number;
  contract_id: string;
  user_id: string;
  user_name: string;
  user_email: string;
  permission_level: string;
  expires_at?: string | null;
  granted_at: string;
}

export interface UserPreferences {
  default_policy_id?: number | null;
  risk_tolerance?: "strict" | "conservative" | "moderate" | "permissive";
  alert_high_risk?: boolean;
  alert_delegation?: boolean;
  weekly_digest?: boolean;
  compact_mode?: boolean;
}

export interface UserProfile {
  id: string;
  email: string;
  name: string;
  title?: string;
  department?: string;
  phone?: string;
  bio?: string;
  jurisdictions?: string[];
  timezone?: string;
  avatar_url?: string;
  org_id: string;
  org_name?: string;
  role_name: string;
  priority: number;
  is_admin: boolean;
  preferences: UserPreferences;
  created_at?: string;
  active_sessions_count?: number;
}

export interface UserSessionItem {
  id: string;
  device_info: string;
  ip_address: string;
  last_active: string;
  expires_at?: string;
  is_current: boolean;
}

export interface ProfileUpdateRequest {
  name?: string;
  title?: string;
  department?: string;
  phone?: string;
  bio?: string;
  jurisdictions?: string[];
  timezone?: string;
  preferences?: UserPreferences;
  avatar_url?: string;
}

