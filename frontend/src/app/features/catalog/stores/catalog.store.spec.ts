import { TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { CatalogStore } from './catalog.store';
import { SearchHit, SearchResponse } from '../models/catalog.models';

describe('CatalogStore (T016: Signal Store for Metadata Discovery)', () => {
  let store: CatalogStore;
  let httpTesting: HttpTestingController;

  const mockHitsPage1: SearchHit[] = [
    {
      id: '11111111-0000-0000-0000-000000000001',
      entity_type: 'TABLE',
      name: 'customers',
      database_name: 'prod_crm',
      schema_name: 'public',
      effective_description: 'CRM Customers table',
      rank: 0.95,
      classification_level: 'CONFIDENTIAL',
      status: 'ACTIVE',
    },
    {
      id: '11111111-0000-0000-0000-000000000002',
      entity_type: 'TABLE',
      name: 'customer_orders',
      database_name: 'prod_crm',
      schema_name: 'public',
      effective_description: 'Customer order history',
      rank: 0.88,
      classification_level: 'INTERNAL',
      status: 'ACTIVE',
    },
  ];

  const mockHitsPage2: SearchHit[] = [
    {
      id: '11111111-0000-0000-0000-000000000003',
      entity_type: 'TABLE',
      name: 'customer_reviews',
      database_name: 'prod_crm',
      schema_name: 'public',
      effective_description: 'Customer feedback ratings',
      rank: 0.72,
      classification_level: 'PUBLIC',
      status: 'ACTIVE',
    },
  ];

  const responsePage1: SearchResponse = {
    items: mockHitsPage1,
    page_info: {
      has_next_page: true,
      next_cursor: 'cursor_page_1_end',
      limit: 50,
    },
  };

  const responsePage2: SearchResponse = {
    items: mockHitsPage2,
    page_info: {
      has_next_page: false,
      next_cursor: null,
      limit: 50,
    },
  };

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        CatalogStore,
        provideHttpClient(),
        provideHttpClientTesting(),
      ],
    });

    store = TestBed.inject(CatalogStore);
    httpTesting = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpTesting.verify();
  });

  it('should initialize with empty signals and inactive loading state', () => {
    expect(store.searchHits()).toEqual([]);
    expect(store.tables()).toEqual([]);
    expect(store.isLoading()).toBe(false);
    expect(store.hasMore()).toBe(false);
  });

  it('should dispatch search query, update searchHits signal, and compute hasMore correctly', async () => {
    const searchPromise = store.search('customer');
    expect(store.isLoading()).toBe(true);

    const req = httpTesting.expectOne('/api/v1/search?q=customer&limit=50&cursor=');
    expect(req.request.method).toBe('GET');
    req.flush(responsePage1);

    await searchPromise;

    expect(store.isLoading()).toBe(false);
    expect(store.searchHits()).toEqual(mockHitsPage1);
    expect(store.hasMore()).toBe(true);
  });

  it('should append subsequent keyset pages using next_cursor on loadNextPage()', async () => {
    // Initial page fetch
    const p1 = store.search('customer');
    const req1 = httpTesting.expectOne('/api/v1/search?q=customer&limit=50&cursor=');
    req1.flush(responsePage1);
    await p1;

    expect(store.searchHits().length).toBe(2);
    expect(store.hasMore()).toBe(true);

    // Fetch next page with cursor
    const p2 = store.loadNextPage();
    const req2 = httpTesting.expectOne('/api/v1/search?q=customer&limit=50&cursor=cursor_page_1_end');
    expect(req2.request.method).toBe('GET');
    req2.flush(responsePage2);
    await p2;

    expect(store.isLoading()).toBe(false);
    expect(store.searchHits().length).toBe(3);
    expect(store.searchHits()).toEqual([...mockHitsPage1, ...mockHitsPage2]);
    expect(store.hasMore()).toBe(false);
  });

  it('should reset searchHits and cursor when a new search query is issued with reset=true', async () => {
    // Initial query
    const p1 = store.search('customer');
    httpTesting.expectOne('/api/v1/search?q=customer&limit=50&cursor=').flush(responsePage1);
    await p1;
    expect(store.searchHits().length).toBe(2);

    // New query with reset
    const p2 = store.search('orders', true);
    expect(store.searchHits()).toEqual([]);

    const req = httpTesting.expectOne('/api/v1/search?q=orders&limit=50&cursor=');
    req.flush({
      items: [mockHitsPage2[0]],
      page_info: { has_next_page: false, next_cursor: null, limit: 50 },
    });
    await p2;

    expect(store.searchHits().length).toBe(1);
    expect(store.searchHits()[0].name).toBe('customer_reviews');
  });

  it('should update effective_description in searchHits reactively via updateDescription()', async () => {
    const p1 = store.search('customer');
    httpTesting.expectOne('/api/v1/search?q=customer&limit=50&cursor=').flush(responsePage1);
    await p1;

    const targetId = mockHitsPage1[0].id;
    const patchPromise = store.updateDescription(targetId, 'Updated Enterprise Customer Master');

    const req = httpTesting.expectOne(`/api/v1/tables/${targetId}/description`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.body).toEqual({ approved_description: 'Updated Enterprise Customer Master' });

    req.flush({
      id: targetId,
      effective_description: 'Updated Enterprise Customer Master',
    });
    await patchPromise;

    const updatedItem = store.searchHits().find((item: SearchHit) => item.id === targetId);
    expect(updatedItem?.effective_description).toBe('Updated Enterprise Customer Master');
  });

  it('should update table owner via updateTableOwner()', async () => {
    const targetId = 'a1111111-1111-1111-1111-111111111111';
    store.setTables([
      {
        id: targetId,
        schema_id: 's1',
        name: 'customers',
        table_type: 'TABLE',
        row_count_estimate: 100,
        size_bytes: 1024,
        status: 'ACTIVE',
        owner: 'old_owner',
      },
    ]);

    const patchPromise = store.updateTableOwner(targetId, 'new_owner@company.internal');

    const req = httpTesting.expectOne(`/api/v1/tables/${targetId}/owner`);
    expect(req.request.method).toBe('PATCH');
    expect(req.request.body).toEqual({ owner: 'new_owner@company.internal' });

    req.flush({
      id: targetId,
      owner: 'new_owner@company.internal',
    });
    const res = await patchPromise;
    expect(res.owner).toBe('new_owner@company.internal');
    expect(store.tables()[0].owner).toBe('new_owner@company.internal');
  });

  it('should include sort_by and min_rows in search request URL when provided', async () => {
    store.search('test', true, { sort_by: 'row_count_desc', min_rows: 10 });
    const req = httpTesting.expectOne(
      '/api/v1/search?q=test&limit=50&cursor=&sort_by=row_count_desc&min_rows=10'
    );
    expect(req.request.method).toBe('GET');
    req.flush(responsePage1);
  });

  it('should reset isLoading flag to false when search encounters an HTTP error', async () => {
    const p = store.search('error_query');
    expect(store.isLoading()).toBe(true);

    const req = httpTesting.expectOne('/api/v1/search?q=error_query&limit=50&cursor=');
    req.error(new ProgressEvent('Network error'), { status: 500, statusText: 'Internal Server Error' });

    await expect(p).rejects.toBeTruthy();
    expect(store.isLoading()).toBe(false);
  });

  it('should consume paginated { items, next_cursor, has_more } from /api/v1/tables/tree/physical and support lazy child loading', async () => {
    const p = store.getPhysicalTree();
    const req = httpTesting.expectOne('/api/v1/tables/tree/physical');
    expect(req.request.method).toBe('GET');
    req.flush({
      items: [
        {
          id: 'conn-1',
          node_type: 'connection',
          name: 'Prod PG',
          parent_id: null,
          has_children: true,
          child_count: 2,
          metadata: {
            database_name: 'prod_db',
            engine_type: 'POSTGRESQL',
            host: '10.0.0.1',
            port: 5432,
            owner: 'dba',
            is_active: true,
          },
        },
      ],
      next_cursor: 'cur-1',
      has_more: true,
    });

    const nodes = await p;
    expect(nodes.length).toBe(1);
    expect(nodes[0].id).toBe('conn-1');
    expect(nodes[0].database_name).toBe('prod_db');
    expect(nodes[0].has_children).toBe(true);
    expect(store.physicalTreeHasMore()).toBe(true);
    expect(store.physicalTreeNextCursor()).toBe('cur-1');

    const childPromise = store.getPhysicalTreeChildren('conn-1', 'schema');
    const childReq = httpTesting.expectOne(
      '/api/v1/tables/tree/physical?parent_id=conn-1&node_type=schema'
    );
    expect(childReq.request.method).toBe('GET');
    childReq.flush({
      items: [
        {
          id: 'sch-1',
          node_type: 'schema',
          name: 'public',
          parent_id: 'conn-1',
          has_children: true,
          child_count: 5,
          metadata: {},
        },
      ],
      next_cursor: null,
      has_more: false,
    });
    const childPage = await childPromise;
    expect(childPage.items.length).toBe(1);
    expect(childPage.items[0].name).toBe('public');
  });

  it('should consume paginated { items, next_cursor, has_more } from /api/v1/categories/tree and support lazy child loading', async () => {
    const p = store.getCategoryTree();
    const req = httpTesting.expectOne('/api/v1/categories/tree');
    expect(req.request.method).toBe('GET');
    req.flush({
      items: [
        {
          id: 'cat-1',
          node_type: 'category',
          name: 'Finance',
          parent_id: null,
          has_children: true,
          child_count: 1,
          metadata: { status: 'ACTIVE', description: 'Financial data', assigned_tables_count: 3 },
        },
      ],
      next_cursor: null,
      has_more: false,
    });

    const cats = await p;
    expect(cats.length).toBe(1);
    expect(cats[0].id).toBe('cat-1');
    expect(cats[0].has_children).toBe(true);

    const childPromise = store.getCategoryTreeChildren('cat-1', 'category');
    const childReq = httpTesting.expectOne(
      '/api/v1/categories/tree?parent_id=cat-1&node_type=category'
    );
    childReq.flush({
      items: [
        {
          id: 'cat-2',
          node_type: 'category',
          name: 'Accounting',
          parent_id: 'cat-1',
          has_children: false,
          child_count: 0,
          metadata: { status: 'ACTIVE' },
        },
      ],
      next_cursor: null,
      has_more: false,
    });
    const childPage = await childPromise;
    expect(childPage.items[0].name).toBe('Accounting');
  });

  it('should handle 202 Accepted in generateAiDescriptions(), poll status_url until COMPLETED, and refresh getTableDetails()', async () => {
    const tableId = 'tbl-ai-1';
    const promise = store.generateAiDescriptions(tableId, 0);

    const postReq = httpTesting.expectOne(`/api/v1/tables/${tableId}/generate-ai-descriptions`);
    expect(postReq.request.method).toBe('POST');
    postReq.flush(
      {
        job_id: 'job-123',
        table_id: tableId,
        status: 'PENDING',
        status_url: '/api/v1/ai/jobs/job-123/status',
      },
      { status: 202, statusText: 'Accepted' }
    );

    await Promise.resolve();
    await Promise.resolve();
    const poll1 = httpTesting.expectOne('/api/v1/ai/jobs/job-123/status');
    poll1.flush({
      job_id: 'job-123',
      status: 'RUNNING',
      progress_current: 1,
      progress_total: 2,
      error_message: null,
    });

    await new Promise((r) => setTimeout(r, 10));
    const poll2 = httpTesting.expectOne('/api/v1/ai/jobs/job-123/status');
    poll2.flush({
      job_id: 'job-123',
      status: 'COMPLETED',
      progress_current: 2,
      progress_total: 2,
      error_message: null,
    });

    await Promise.resolve();
    await Promise.resolve();
    const detailReq = httpTesting.expectOne(`/api/v1/tables/${tableId}`);
    expect(detailReq.request.method).toBe('GET');
    detailReq.flush({
      id: tableId,
      name: 'orders',
      ai_suggested_description: 'جدول سفارشات',
      columns: [],
    });

    const detail = await promise;
    expect(detail.id).toBe(tableId);
    expect(detail.ai_suggested_description).toBe('جدول سفارشات');
  });
});
