import { Injectable, computed, inject, signal } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { firstValueFrom } from 'rxjs';
import {
  AiJobAcceptedResponse,
  AiJobStatusResponse,
  BulkTagRequest,
  CatalogObjectsResponse,
  CategoryTreeNode,
  ChangeLogItem,
  ColumnItem,
  KeysetPageInfo,
  PaginatedTreeResponse,
  PhysicalDatabaseNode,
  SearchHit,
  SearchResponse,
  TableDetail,
  TableItem,
  TreeNodeItem,
} from '../models/catalog.models';

export interface CatalogFilterOptions {
  database?: string;
  schema?: string;
  classification?: string;
  status?: string;
  tag?: string;
  category?: string;
  missing_descriptions_only?: boolean;
  sort_by?: string;
  min_rows?: number;
}

@Injectable({
  providedIn: 'root',
})
export class CatalogStore {
  private readonly http = inject(HttpClient);

  // Private state signals
  private readonly _tables = signal<TableItem[]>([]);
  private readonly _searchHits = signal<SearchHit[]>([]);
  private readonly _pageInfo = signal<KeysetPageInfo | null>(null);
  private readonly _isLoading = signal<boolean>(false);
  private readonly _activeFilter = signal<string>('');
  private readonly _activeFilterOptions = signal<CatalogFilterOptions>({});
  private readonly _error = signal<string | null>(null);
  private readonly _physicalTreeNextCursor = signal<string | null>(null);
  private readonly _physicalTreeHasMore = signal<boolean>(false);
  private readonly _categoryTreeNextCursor = signal<string | null>(null);
  private readonly _categoryTreeHasMore = signal<boolean>(false);

  // Public readonly selectors
  readonly tables = this._tables.asReadonly();
  readonly searchHits = this._searchHits.asReadonly();
  readonly isLoading = this._isLoading.asReadonly();
  readonly pageInfo = this._pageInfo.asReadonly();
  readonly activeFilter = this._activeFilter.asReadonly();
  readonly activeFilterOptions = this._activeFilterOptions.asReadonly();
  readonly error = this._error.asReadonly();
  readonly physicalTreeNextCursor = this._physicalTreeNextCursor.asReadonly();
  readonly physicalTreeHasMore = this._physicalTreeHasMore.asReadonly();
  readonly categoryTreeNextCursor = this._categoryTreeNextCursor.asReadonly();
  readonly categoryTreeHasMore = this._categoryTreeHasMore.asReadonly();

  // Computed signals
  readonly hasMore = computed<boolean>(() => this._pageInfo()?.has_next_page ?? false);
  readonly totalHitCount = computed<number>(() => this._searchHits().length);

  /**
   * Executes keyset-paginated search against the catalog API.
   * If reset is true, clears accumulated results and starts from beginning.
   */
  async search(
    query: string = '',
    reset: boolean = true,
    filters?: CatalogFilterOptions
  ): Promise<void> {
    if (reset) {
      this._searchHits.set([]);
      this._pageInfo.set(null);
      this._activeFilter.set(query);
      if (filters !== undefined) {
        this._activeFilterOptions.set(filters);
      }
    }

    this._isLoading.set(true);
    this._error.set(null);

    const activeOpts = filters !== undefined ? filters : this._activeFilterOptions();
    const cursor = reset ? '' : (this._pageInfo()?.next_cursor || '');
    let url = `/api/v1/search?q=${encodeURIComponent(query)}&limit=50&cursor=${cursor}`;

    if (activeOpts.database) {
      url += `&database=${encodeURIComponent(activeOpts.database)}`;
    }
    if (activeOpts.schema) {
      url += `&schema=${encodeURIComponent(activeOpts.schema)}`;
    }
    if (activeOpts.classification) {
      url += `&classification=${encodeURIComponent(activeOpts.classification)}`;
    }
    if (activeOpts.status) {
      url += `&status=${encodeURIComponent(activeOpts.status)}`;
    }
    if (activeOpts.tag) {
      url += `&tag=${encodeURIComponent(activeOpts.tag)}`;
    }
    if (activeOpts.category) {
      url += `&category=${encodeURIComponent(activeOpts.category)}`;
    }
    if (activeOpts.missing_descriptions_only) {
      url += `&missing_descriptions_only=true`;
    }
    if (activeOpts.sort_by) {
      url += `&sort_by=${encodeURIComponent(activeOpts.sort_by)}`;
    }
    if (activeOpts.min_rows !== undefined && activeOpts.min_rows !== null) {
      url += `&min_rows=${activeOpts.min_rows}`;
    }

    try {
      const resp = await firstValueFrom(this.http.get<SearchResponse>(url));
      this._searchHits.update(current => (reset ? resp.items : [...current, ...resp.items]));
      this._pageInfo.set(resp.page_info);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Catalog search request failed';
      this._error.set(msg);
      throw err;
    } finally {
      this._isLoading.set(false);
    }
  }

  /**
   * Appends the next keyset page to the existing search results.
   */
  async loadNextPage(): Promise<void> {
    if (this._isLoading() || !this.hasMore()) {
      return;
    }
    const currentQuery = this._activeFilter();
    await this.search(currentQuery, false);
  }

  /**
   * Updates approved description for a table and synchronizes reactive state.
   */
  async updateDescription(tableId: string, approvedDescription: string): Promise<void> {
    const updated = await firstValueFrom(
      this.http.patch<{ id: string; effective_description: string }>(
        `/api/v1/tables/${tableId}/description`,
        { approved_description: approvedDescription }
      )
    );

    const newDesc = updated.effective_description;

    this._tables.update(list =>
      list.map(t => (t.id === tableId ? { ...t, effective_description: newDesc } : t))
    );

    this._searchHits.update(list =>
      list.map(hit => (hit.id === tableId ? { ...hit, approved_description: newDesc, effective_description: newDesc } : hit))
    );
  }

  /**
   * Updates owner for a table and synchronizes reactive state.
   */
  async updateTableOwner(tableId: string, owner: string): Promise<TableDetail> {
    const updated = await firstValueFrom(
      this.http.patch<TableDetail>(
        `/api/v1/tables/${tableId}/owner`,
        { owner }
      )
    );

    this._tables.update(list =>
      list.map(t => (t.id === tableId ? { ...t, owner: updated.owner } : t))
    );

    return updated;
  }

  /**
   * Retrieves full table details including columns and tags.
   */
  async getTableDetails(tableId: string): Promise<TableDetail> {
    return firstValueFrom(this.http.get<TableDetail>(`/api/v1/tables/${tableId}`));
  }

  /**
   * Generates AI-suggested descriptions for a table and its columns via async 202 job + polling.
   */
  async generateAiDescriptions(
    tableId: string,
    pollIntervalMs = 1500,
    useKnowledgeDocs = true
  ): Promise<TableDetail> {
    const accepted = await firstValueFrom(
      this.http.post<AiJobAcceptedResponse>(`/api/v1/tables/${tableId}/generate-ai-descriptions`, {
        use_knowledge_docs: useKnowledgeDocs,
      })
    );

    const statusUrl = accepted.status_url || `/api/v1/ai/jobs/${accepted.job_id}/status`;
    const maxAttempts = 200;
    for (let attempt = 0; attempt < maxAttempts; attempt++) {
      const jobStatus = await firstValueFrom(this.http.get<AiJobStatusResponse>(statusUrl));
      if (jobStatus.status === 'COMPLETED') {
        return this.getTableDetails(tableId);
      }
      if (jobStatus.status === 'FAILED') {
        throw new Error(jobStatus.error_message || 'تولید توضیحات هوشمند با خطا مواجه شد.');
      }
      if (pollIntervalMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, pollIntervalMs));
      } else {
        await new Promise((resolve) => setTimeout(resolve, 0));
      }
    }

    throw new Error('زمان انتظار برای تکمیل تولید توضیحات هوشمند به پایان رسید.');
  }

  /**
   * Approves AI-suggested description for a table.
   */
  async approveAiTableDescription(tableId: string): Promise<TableDetail> {
    const updated = await firstValueFrom(
      this.http.post<TableDetail>(`/api/v1/tables/${tableId}/approve-ai-description`, {})
    );
    this._tables.update((list) =>
      list.map((t) => (t.id === tableId ? { ...t, effective_description: updated.effective_description } : t))
    );
    this._searchHits.update((list) =>
      list.map((hit) =>
        hit.id === tableId
          ? {
              ...hit,
              approved_description: updated.approved_description,
              effective_description: updated.effective_description,
              description_source: updated.description_source,
            }
          : hit
      )
    );
    return updated;
  }

  /**
   * Approves AI-suggested description for a column (optionally specifying which suggestion was chosen).
   */
  async approveAiColumnDescription(columnId: string, selectedDescription?: string): Promise<ColumnItem> {
    const body = selectedDescription?.trim()
      ? { selected_description: selectedDescription.trim() }
      : {};
    return firstValueFrom(
      this.http.post<ColumnItem>(`/api/v1/columns/${columnId}/approve-ai-description`, body)
    );
  }

  /**
   * Updates approved description for a column.
   */
  async updateColumnDescription(columnId: string, approvedDescription: string): Promise<ColumnItem> {
    return firstValueFrom(
      this.http.patch<ColumnItem>(`/api/v1/columns/${columnId}/description`, {
        approved_description: approvedDescription,
      })
    );
  }

  /**
   * Updates security classification for a column.
   */
  async updateColumnClassification(columnId: string, classificationLevel: string): Promise<ColumnItem> {
    return firstValueFrom(
      this.http.patch<ColumnItem>(`/api/v1/columns/${columnId}/classification`, {
        classification_level: classificationLevel,
      })
    );
  }

  /**
   * Fetches change log history for a table.
   */
  async getTableHistory(tableId: string): Promise<ChangeLogItem[]> {
    return firstValueFrom(this.http.get<ChangeLogItem[]>(`/api/v1/tables/${tableId}/change-logs`));
  }

  /**
   * Fetches physical database tree (top-level connections) with optional advanced search and filtering.
   */
  async getPhysicalTree(filters?: {
    search?: string;
    engine_type?: string;
    host?: string;
    owner?: string;
    is_active?: boolean;
    cursor?: string;
    limit?: number;
  }): Promise<PhysicalDatabaseNode[]> {
    let params = new HttpParams();
    if (filters?.search) params = params.set('search', filters.search);
    if (filters?.engine_type) params = params.set('engine_type', filters.engine_type);
    if (filters?.host) params = params.set('host', filters.host);
    if (filters?.owner) params = params.set('owner', filters.owner);
    if (filters?.is_active !== undefined) params = params.set('is_active', String(filters.is_active));
    if (filters?.cursor) params = params.set('cursor', filters.cursor);
    if (filters?.limit !== undefined) params = params.set('limit', String(filters.limit));

    const res = await firstValueFrom(
      this.http.get<PaginatedTreeResponse>('/api/v1/tables/tree/physical', { params })
    );
    this._physicalTreeNextCursor.set(res.next_cursor ?? null);
    this._physicalTreeHasMore.set(Boolean(res.has_more));
    return (res.items || []).map((item: TreeNodeItem) => ({
      id: item.id,
      name: item.name,
      database_name: item.metadata?.['database_name'] ?? item.name,
      engine_type: item.metadata?.['engine_type'] ?? '',
      host: item.metadata?.['host'] ?? null,
      port: item.metadata?.['port'] ?? null,
      owner: item.metadata?.['owner'] ?? null,
      collation: item.metadata?.['collation'] ?? null,
      is_active: item.metadata?.['is_active'] ?? true,
      has_children: item.has_children,
      child_count: item.child_count,
      schemas: [],
    }));
  }

  /**
   * Lazy-loads child nodes (schemas or tables) for a physical tree node.
   */
  async getPhysicalTreeChildren(
    parentId: string,
    nodeType: 'schema' | 'table',
    cursor?: string,
    limit?: number
  ): Promise<PaginatedTreeResponse> {
    let params = new HttpParams()
      .set('parent_id', parentId)
      .set('node_type', nodeType);
    if (cursor) params = params.set('cursor', cursor);
    if (limit !== undefined) params = params.set('limit', String(limit));
    return firstValueFrom(this.http.get<PaginatedTreeResponse>('/api/v1/tables/tree/physical', { params }));
  }

  /**
   * Fetches dedicated catalog objects (Tables, Views, Indexes, Procedures, Functions) for a given scope.
   */
  async getCatalogObjects(scope?: {
    database?: string;
    schema?: string;
    table_id?: string;
    object_type?: string;
  }): Promise<CatalogObjectsResponse> {
    let params = new HttpParams();
    if (scope?.database) params = params.set('database', scope.database);
    if (scope?.schema) params = params.set('schema', scope.schema);
    if (scope?.table_id) params = params.set('table_id', scope.table_id);
    if (scope?.object_type) params = params.set('object_type', scope.object_type);
    return firstValueFrom(this.http.get<CatalogObjectsResponse>('/api/v1/catalog/objects', { params }));
  }

  /**
   * Fetches category business hierarchy tree (root level).
   */
  async getCategoryTree(cursor?: string, limit?: number): Promise<CategoryTreeNode[]> {
    let params = new HttpParams();
    if (cursor) params = params.set('cursor', cursor);
    if (limit !== undefined) params = params.set('limit', String(limit));
    const res = await firstValueFrom(
      this.http.get<PaginatedTreeResponse>('/api/v1/categories/tree', { params })
    );
    this._categoryTreeNextCursor.set(res.next_cursor ?? null);
    this._categoryTreeHasMore.set(Boolean(res.has_more));
    return (res.items || []).map((item: TreeNodeItem) => ({
      id: item.id,
      name: item.name,
      description: item.metadata?.['description'] ?? null,
      parent_id: item.parent_id ?? null,
      status: item.metadata?.['status'] ?? 'ACTIVE',
      assigned_tables_count: item.metadata?.['assigned_tables_count'] ?? 0,
      assigned_databases_count: item.metadata?.['assigned_databases_count'] ?? 0,
      children_count: item.metadata?.['subcategories_count'] ?? item.child_count,
      has_children: item.has_children,
      child_count: item.child_count,
      tables: [],
      databases: [],
      children: [],
    }));
  }

  /**
   * Lazy-loads child categories or assigned items for a category node.
   */
  async getCategoryTreeChildren(
    parentId: string,
    nodeType: 'category' | 'items' = 'category',
    cursor?: string,
    limit?: number
  ): Promise<PaginatedTreeResponse> {
    let params = new HttpParams()
      .set('parent_id', parentId)
      .set('node_type', nodeType);
    if (cursor) params = params.set('cursor', cursor);
    if (limit !== undefined) params = params.set('limit', String(limit));
    return firstValueFrom(this.http.get<PaginatedTreeResponse>('/api/v1/categories/tree', { params }));
  }

  async loadCategoryTree(): Promise<CategoryTreeNode[]> {
    return this.getCategoryTree();
  }

  /**
   * Executes bulk tag assignment across entities.
   */
  async bulkTag(request: BulkTagRequest): Promise<{ success: boolean; affected_count: number }> {
    return firstValueFrom(
      this.http.post<{ success: boolean; affected_count: number }>('/api/v1/tags/bulk-assign', request)
    );
  }

  /**
   * Sets searchHits directly (useful for testing and component state priming).
   */
  setSearchHits(hits: SearchHit[]): void {
    this._searchHits.set(hits);
  }

  /**
   * Sets tables directly.
   */
  setTables(tables: TableItem[]): void {
    this._tables.set(tables);
  }

  /**
   * Resets all store state to initial defaults.
   */
  reset(): void {
    this._tables.set([]);
    this._searchHits.set([]);
    this._pageInfo.set(null);
    this._isLoading.set(false);
    this._activeFilter.set('');
    this._activeFilterOptions.set({});
    this._error.set(null);
  }
}
