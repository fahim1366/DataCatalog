import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';

export type KnowledgeScopeType = 'GLOBAL' | 'DATABASE' | 'SCHEMA' | 'CATEGORY';
export type KnowledgeDocumentStatus = 'PENDING' | 'INDEXING' | 'READY' | 'FAILED';

export interface KnowledgeDocumentItem {
  id: string;
  title: string;
  filename: string;
  mime_type: string;
  file_size_bytes: number;
  sha256_hash: string;
  scope_type: KnowledgeScopeType;
  scope_id: string | null;
  status: KnowledgeDocumentStatus;
  chunk_count: number;
  error_message: string | null;
  uploaded_by_id: string | null;
  uploaded_by_username: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeDocumentListResponse {
  items: KnowledgeDocumentItem[];
  total: number;
  page: number;
  page_size: number;
}

@Injectable({
  providedIn: 'root',
})
export class KnowledgeBaseService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = '/api/v1/ai/documents';

  listDocuments(
    page = 1,
    pageSize = 20,
    filters?: {
      scope_type?: KnowledgeScopeType | '';
      scope_id?: string;
      status?: KnowledgeDocumentStatus | '';
    }
  ): Observable<KnowledgeDocumentListResponse> {
    let params = new HttpParams()
      .set('page', String(page))
      .set('page_size', String(pageSize));

    if (filters?.scope_type) {
      params = params.set('scope_type', filters.scope_type);
    }
    if (filters?.scope_id?.trim()) {
      params = params.set('scope_id', filters.scope_id.trim());
    }
    if (filters?.status) {
      params = params.set('status', filters.status);
    }

    return this.http.get<KnowledgeDocumentListResponse>(this.baseUrl, { params });
  }

  uploadDocument(
    file: File,
    scopeType: KnowledgeScopeType,
    scopeId?: string,
    title?: string
  ): Observable<KnowledgeDocumentItem> {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('scope_type', scopeType);
    if (scopeType !== 'GLOBAL' && scopeId?.trim()) {
      formData.append('scope_id', scopeId.trim());
    }
    if (title?.trim()) {
      formData.append('title', title.trim());
    }
    return this.http.post<KnowledgeDocumentItem>(this.baseUrl, formData);
  }

  reindexDocument(documentId: string): Observable<KnowledgeDocumentItem> {
    return this.http.post<KnowledgeDocumentItem>(`${this.baseUrl}/${documentId}/reindex`, {});
  }

  deleteDocument(documentId: string): Observable<void> {
    return this.http.delete<void>(`${this.baseUrl}/${documentId}`);
  }
}
