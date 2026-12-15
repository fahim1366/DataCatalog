import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';

export interface AiHealthResponse {
  available: boolean;
  models: string[];
  base_url: string;
  configured_model: string;
}

export interface AiIndexResponse {
  indexed: number;
  skipped: number;
  total: number;
}

export interface TableAiSource {
  source_type?: 'TABLE';
  table_id: string;
  database_name: string;
  schema_name: string;
  table_name: string;
  relevance_score: number;
}

export interface DocumentAiSource {
  source_type: 'DOCUMENT';
  document_id: string;
  document_title: string;
  filename: string;
  page_number?: number | null;
  relevance_score: number;
}

export type AiAskSource = TableAiSource | DocumentAiSource;

export interface AiAskResponse {
  answer: string;
  sources: AiAskSource[];
  model: string;
}

export interface AiAskRequest {
  question: string;
  database?: string;
  top_k?: number;
}

@Injectable({
  providedIn: 'root',
})
export class AiCopilotService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = '/api/v1/ai';

  getHealth(): Observable<AiHealthResponse> {
    return this.http.get<AiHealthResponse>(`${this.baseUrl}/health`);
  }

  indexMetadata(connectionId?: string): Observable<AiIndexResponse> {
    let params = new HttpParams();
    if (connectionId && connectionId.trim()) {
      params = params.set('connection_id', connectionId.trim());
    }
    return this.http.post<AiIndexResponse>(`${this.baseUrl}/index`, {}, { params });
  }

  ask(question: string, database?: string, topK = 6): Observable<AiAskResponse> {
    const payload: AiAskRequest = {
      question,
      top_k: topK,
    };
    if (database && database.trim()) {
      payload.database = database.trim();
    }
    return this.http.post<AiAskResponse>(`${this.baseUrl}/ask`, payload);
  }
}
