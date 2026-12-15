export interface DatabaseUserItem {
  oid: string;
  username: string;
  can_login: boolean;
  is_superuser: boolean;
  can_create_db: boolean;
  can_create_role: boolean;
  connection_limit: number;
  valid_until: string | null;
  member_of_roles: string[];
  active_sessions: number;
  description: string | null;
}

export interface DbUserMonitorResponse {
  connection_id: string;
  server_host: string;
  server_port: number;
  engine_type: string;
  database_name: string;
  assigned_expert_id: string | null;
  assigned_expert_name: string | null;
  assigned_at: string | null;
  users: DatabaseUserItem[];
}

export interface UpdateConnectionAssignmentRequest {
  assigned_expert_id: string | null;
  assigned_expert_name: string | null;
  assigned_at: string | null;
}

export interface ConnectionAssignmentResponse {
  connection_id: string;
  assigned_expert_id: string | null;
  assigned_expert_name: string | null;
  assigned_at: string | null;
}

export interface UpdateDbUserDescriptionRequest {
  description: string | null;
}

export interface DbUserDescriptionResponse {
  connection_id: string;
  db_username: string;
  description: string | null;
  updated_by_id: string | null;
  updated_at: string;
}
