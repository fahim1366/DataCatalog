import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { provideRouter, Router } from '@angular/router';
import { By } from '@angular/platform-browser';
import { ScheduleManagementComponent, SyncScheduleData } from './schedule-management.component';
import { DatabaseConnection } from '../connections/models/connection.models';
import { CategoryResponse } from '../taxonomy/services/category.service';

describe('ScheduleManagementComponent', () => {
  let fixture: ComponentFixture<ScheduleManagementComponent>;
  let component: ScheduleManagementComponent;
  let httpMock: HttpTestingController;

  const mockCategories: CategoryResponse[] = [
    {
      id: 'cat-sales',
      name: 'فروش و بازاریابی',
      description: null,
      parent_id: null,
      status: 'ACTIVE',
      assigned_tables_count: 0,
    },
    {
      id: 'cat-sales-crm',
      name: 'سیستم CRM',
      description: null,
      parent_id: 'cat-sales',
      status: 'ACTIVE',
      assigned_tables_count: 3,
    },
    {
      id: 'cat-inactive',
      name: 'دسته غیرفعال',
      description: null,
      parent_id: null,
      status: 'INACTIVE',
      assigned_tables_count: 0,
    },
  ];

  const mockConnections: DatabaseConnection[] = [
    {
      id: 'conn-crm',
      name: 'CRM Database',
      engine_type: 'POSTGRESQL',
      database_name: 'crm_db',
      host: '10.0.0.5',
      port: 5432,
      owner: 'sales_team',
      is_active: true,
      category_id: 'cat-sales-crm',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    },
    {
      id: 'conn-uncat',
      name: 'Standalone Analytics DB',
      engine_type: 'CLICKHOUSE',
      database_name: 'analytics_raw',
      host: '10.0.0.99',
      port: 8123,
      owner: 'bi_team',
      is_active: true,
      category_id: null as any,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
    },
  ];

  const mockSchedule: SyncScheduleData = {
    id: 'sched-1',
    connection_id: 'conn-crm',
    cron_expression: '0 2 * * *',
    is_enabled: true,
    last_run_at: '2026-11-24T02:00:00Z',
    last_run_status: 'SUCCESS',
    last_run_message: 'همگام‌سازی با موفقیت انجام شد.',
    next_run_at: '2026-11-25T02:00:00Z',
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-24T02:00:00Z',
  };

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [ScheduleManagementComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])],
    }).compileComponents();

    httpMock = TestBed.inject(HttpTestingController);
    fixture = TestBed.createComponent(ScheduleManagementComponent);
    component = fixture.componentInstance;
  });

  afterEach(() => {
    httpMock.verify();
  });

  function setupInitialData() {
    fixture.detectChanges();

    const reqCat = httpMock.expectOne('/api/v1/categories');
    expect(reqCat.request.method).toBe('GET');
    reqCat.flush(mockCategories);

    const reqConn = httpMock.expectOne('/api/v1/connections');
    expect(reqConn.request.method).toBe('GET');
    reqConn.flush(mockConnections);

    // Initial connection auto-selected: conn-crm
    const reqSched = httpMock.expectOne('/api/v1/connections/conn-crm/schedule');
    expect(reqSched.request.method).toBe('GET');
    reqSched.flush(mockSchedule);

    fixture.detectChanges();
  }

  it('should initialize and load categories and connections into hierarchical tree with uncategorized branch', () => {
    setupInitialData();

    expect(component.rawCategories().length).toBe(1);
    expect(component.connections().length).toBe(2);

    const displayTree = component.displayTree();
    expect(displayTree.length).toBe(1);
    expect(displayTree[0].name).toBe('فروش و بازاریابی');
    expect(displayTree[0].totalDatabasesCount).toBe(1);
    expect(displayTree[0].children.length).toBe(1);
    expect(displayTree[0].children[0].name).toBe('سیستم CRM');
    expect(displayTree[0].children[0].connections.length).toBe(1);
    expect(displayTree[0].children[0].connections[0].id).toBe('conn-crm');

    const uncatNode = component.uncategorizedNode();
    expect(uncatNode).toBeTruthy();
    expect(uncatNode!.name).toBe('پایگاه‌های داده دسته‌بندی‌نشده');
    expect(uncatNode!.connections.length).toBe(1);
    expect(uncatNode!.connections[0].name).toBe('Standalone Analytics DB');

    expect(component.totalFilteredDatabasesCount()).toBe(2);
    expect(component.selectedDatabase()?.id).toBe('conn-crm');
    expect(component.selectedDatabase()?.category_name).toBe('سیستم CRM');

    // Both subcategory databases and uncategorized databases should be rendered in DOM
    const dbCards = fixture.debugElement.queryAll(By.css('.connection-card-btn'));
    expect(dbCards.length).toBe(2);
  });

  it('should filter tree by multi-criteria search and clear filters', () => {
    setupInitialData();

    // Filter by engine CLICKHOUSE
    component.filterEngineType.set('CLICKHOUSE');
    fixture.detectChanges();

    expect(component.hasActiveTreeFilters()).toBe(true);
    expect(component.displayTree().length).toBe(0); // CRM db is POSTGRESQL
    expect(component.uncategorizedNode()?.connections.length).toBe(1);
    expect(component.totalFilteredDatabasesCount()).toBe(1);

    // Clear filters
    component.clearTreeFilters();
    fixture.detectChanges();

    expect(component.hasActiveTreeFilters()).toBe(false);
    expect(component.displayTree().length).toBe(1);
    expect(component.totalFilteredDatabasesCount()).toBe(2);
  });

  it('should update cron expression and enable schedule when preset chip is clicked', () => {
    setupInitialData();
    component.scheduleForm.patchValue({ is_enabled: false });

    const preset = component.cronPresets[0]; // '0 */6 * * *'
    component.applyPreset(preset);

    expect(component.scheduleForm.controls.cron_expression.value).toBe('0 */6 * * *');
    expect(component.scheduleForm.controls.is_enabled.value).toBe(true);
    expect(component.cronHumanPreview()).toContain('هر ۶ ساعت');
  });

  it('should save schedule when form is submitted', () => {
    setupInitialData();

    component.scheduleForm.patchValue({
      cron_expression: '0 3 * * *',
      is_enabled: true,
    });

    component.saveSchedule();

    const req = httpMock.expectOne('/api/v1/connections/conn-crm/schedule');
    expect(req.request.method).toBe('PUT');
    expect(req.request.body).toEqual({
      cron_expression: '0 3 * * *',
      is_enabled: true,
    });

    req.flush({
      ...mockSchedule,
      cron_expression: '0 3 * * *',
    });

    expect(component.toastMessage()).toContain('با موفقیت ذخیره شد');
  });

  it('should trigger manual sync on triggerSyncNow', () => {
    setupInitialData();

    component.triggerSyncNow();

    const req = httpMock.expectOne('/api/v1/connections/conn-crm/sync');
    expect(req.request.method).toBe('POST');
    req.flush(mockSchedule);

    expect(component.toastMessage()).toContain('با موفقیت انجام شد');
  });

  it('should show only one save button and navigate to /sync-monitor after batch schedule save', () => {
    setupInitialData();
    const router = TestBed.inject(Router);
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(true);

    // Initially only single save button is shown
    expect(fixture.debugElement.queryAll(By.css('.form-actions .save-btn')).length).toBe(1);

    component.selectAllVisible();
    fixture.detectChanges();
    expect(component.selectedConnectionIds().size).toBe(2);
    expect(component.isCategoryChecked(component.displayTree()[0])).toBe(true);

    // Still only ONE save button (batch save) when group is selected
    const saveButtons = fixture.debugElement.queryAll(By.css('.form-actions .save-btn'));
    expect(saveButtons.length).toBe(1);
    expect(saveButtons[0].nativeElement.textContent).toContain('ذخیره زمان‌بندی گروهی');

    component.scheduleForm.patchValue({
      cron_expression: '0 */4 * * *',
      is_enabled: true,
    });
    component.saveBatchSchedule();

    const batchReq = httpMock.expectOne('/api/v1/connections/batch-schedule');
    expect(batchReq.request.method).toBe('POST');
    expect(batchReq.request.body.connection_ids.length).toBe(2);
    expect(batchReq.request.body.cron_expression).toBe('0 */4 * * *');
    expect(batchReq.request.body.is_enabled).toBe(true);

    batchReq.flush({ updated_count: 2, cron_expression: '0 */4 * * *', is_enabled: true });

    expect(component.toastMessage()).toContain('زمان‌بندی گروهی برای 2 پایگاه داده');
    expect(navigateSpy).toHaveBeenCalledWith(['/sync-monitor']);
  });
});
