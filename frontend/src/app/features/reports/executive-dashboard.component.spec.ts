import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { provideRouter } from '@angular/router';
import { By } from '@angular/platform-browser';
import { of, throwError } from 'rxjs';
import { ExecutiveDashboardComponent } from './executive-dashboard.component';
import { CompletenessGaugeComponent } from './completeness-gauge.component';
import { ClassificationSunburstComponent } from './classification-sunburst.component';
import { ReportService } from './services/report.service';
import { RbacService } from '../../core/auth/rbac.service';
import {
  CompletenessReport,
  ClassificationReport,
  ReportRefreshResponse,
} from './models/report.models';

// Setup Mock Canvas 2D context and ResizeObserver for jsdom environment
beforeAll(() => {
  if (typeof globalThis !== 'undefined') {
    if (!(globalThis as any).ResizeObserver) {
      (globalThis as any).ResizeObserver = class ResizeObserver {
        observe() {}
        unobserve() {}
        disconnect() {}
      };
    }
  }

  if (typeof window !== 'undefined') {
    if (!window.ResizeObserver) {
      (window as any).ResizeObserver = class ResizeObserver {
        observe() {}
        unobserve() {}
        disconnect() {}
      };
    }

    if (window.HTMLCanvasElement) {
      const originalGetContext = window.HTMLCanvasElement.prototype.getContext;
      window.HTMLCanvasElement.prototype.getContext = function (contextId: string, ...args: any[]): any {
        if (contextId === '2d') {
          const mockCtx: any = new Proxy(
            {
              canvas: this,
              measureText: () => ({ width: 0 }),
            },
            {
              get: (target: any, prop: string | symbol) => {
                if (prop in target) return target[prop];
                if (prop === 'createLinearGradient' || prop === 'createRadialGradient') {
                  return () => ({ addColorStop: () => {} });
                }
                return () => {};
              },
              set: (target: any, prop: string | symbol, value: any) => {
                target[prop] = value;
                return true;
              },
            }
          );
          return mockCtx;
        }
        return originalGetContext ? originalGetContext.apply(this, [contextId, ...args] as any) : null;
      };
    }
  }
});

describe('Executive Governance Reporting Dashboard (T044: Apache ECharts Executive Widgets)', () => {
  const mockCompletenessReport: CompletenessReport = {
    overall_completeness_pct: 84.5,
    total_databases: 800,
    total_tables: 160000,
    total_columns: 5000000,
    database_breakdown: [
      {
        connection_id: '11111111-1111-1111-1111-111111111111',
        database_name: 'prod_orders_db',
        table_count: 320,
        tables_with_desc: 290,
        tables_with_owner: 310,
        completeness_pct: 90.63,
      },
      {
        connection_id: '22222222-2222-2222-2222-222222222222',
        database_name: 'analytics_dw',
        table_count: 850,
        tables_with_desc: 680,
        tables_with_owner: 720,
        completeness_pct: 80.0,
      },
    ],
  };

  const mockClassificationReport: ClassificationReport = {
    total_classified_columns: 42150,
    breakdown: [
      {
        classification_level: 'PUBLIC',
        column_count: 25000,
        affected_table_count: 8200,
      },
      {
        classification_level: 'INTERNAL',
        column_count: 12000,
        affected_table_count: 4500,
      },
      {
        classification_level: 'CONFIDENTIAL',
        column_count: 3500,
        affected_table_count: 1200,
      },
      {
        classification_level: 'RESTRICTED',
        column_count: 1650,
        affected_table_count: 550,
      },
    ],
  };

  const mockRefreshResponse: ReportRefreshResponse = {
    status: 'SUCCESS',
    message: 'Materialized views refreshed concurrently.',
    refreshed_views: ['mv_metadata_completeness', 'mv_classification_distribution'],
  };

  describe('CompletenessGaugeComponent', () => {
    let fixture: ComponentFixture<CompletenessGaugeComponent>;
    let component: CompletenessGaugeComponent;

    beforeEach(async () => {
      await TestBed.configureTestingModule({
        imports: [CompletenessGaugeComponent],
      }).compileComponents();

      fixture = TestBed.createComponent(CompletenessGaugeComponent);
      component = fixture.componentInstance;
    });

    it('should create the CompletenessGaugeComponent instance', () => {
      expect(component).toBeTruthy();
    });

    it('should compute gauge chart options with Canvas renderer and score data', () => {
      fixture.componentRef.setInput('score', 84.5);
      fixture.detectChanges();

      const options = component.chartOptions();
      expect(options).toBeDefined();
      expect(options['series']).toBeDefined();
      const series = (options['series'] as any)[0];
      expect(series.type).toBe('gauge');
      expect(series.center).toEqual(['50%', '52%']);
      expect(series.radius).toBe('82%');
      expect(series.title.offsetCenter).toEqual([0, '42%']);
      expect(series.detail.offsetCenter).toEqual([0, '12%']);
      expect(series.min).toBe(0);
      expect(series.max).toBe(100);
      expect(series.data[0].value).toBe(84.5);
      expect(series.data[0].name).toBe('نرخ تکمیل');
    });

    it('should update chart options dynamically when score input changes', () => {
      fixture.componentRef.setInput('score', 92.0);
      fixture.detectChanges();

      const updatedOptions = component.chartOptions();
      const series = (updatedOptions['series'] as any)[0];
      expect(series.data[0].value).toBe(92.0);
    });
  });

  describe('ClassificationSunburstComponent', () => {
    let fixture: ComponentFixture<ClassificationSunburstComponent>;
    let component: ClassificationSunburstComponent;

    beforeEach(async () => {
      await TestBed.configureTestingModule({
        imports: [ClassificationSunburstComponent],
      }).compileComponents();

      fixture = TestBed.createComponent(ClassificationSunburstComponent);
      component = fixture.componentInstance;
    });

    it('should create the ClassificationSunburstComponent instance', () => {
      expect(component).toBeTruthy();
    });

    it('should compute donut chart options mapping classification breakdown data', () => {
      fixture.componentRef.setInput('report', mockClassificationReport);
      fixture.detectChanges();

      const options = component.chartOptions();
      expect(options).toBeDefined();
      expect(options['series']).toBeDefined();
      const series = (options['series'] as any)[0];
      expect(series.type).toBe('pie');
      expect(series.radius).toEqual(['48%', '72%']);
      expect(series.center).toEqual(['50%', '46%']);
      expect(series.avoidLabelOverlap).toBe(true);
      expect(series.data.length).toBe(4);
      expect(series.data[0].name).toBe('PUBLIC');
      expect(series.data[0].value).toBe(25000);
      expect(series.data[3].name).toBe('RESTRICTED');
      expect(series.data[3].value).toBe(1650);
    });
  });

  describe('ExecutiveDashboardComponent', () => {
    let fixture: ComponentFixture<ExecutiveDashboardComponent>;
    let component: ExecutiveDashboardComponent;
    let reportService: ReportService;

    beforeEach(async () => {
      await TestBed.configureTestingModule({
        imports: [
          ExecutiveDashboardComponent,
          CompletenessGaugeComponent,
          ClassificationSunburstComponent,
        ],
        providers: [
          provideRouter([]),
          ReportService,
          provideHttpClient(),
          provideHttpClientTesting(),
          {
            provide: RbacService,
            useValue: {
              hasPermission: () => true,
              currentUser: () => ({ is_superadmin: true }),
            },
          },
        ],
      }).compileComponents();

      reportService = TestBed.inject(ReportService);
      vi.spyOn(reportService, 'getCompletenessReport').mockReturnValue(of(mockCompletenessReport));
      vi.spyOn(reportService, 'getClassificationDistribution').mockReturnValue(
        of(mockClassificationReport)
      );
      vi.spyOn(reportService, 'getReportPreview').mockReturnValue(of([]));
      vi.spyOn(reportService, 'refreshMaterializedViews').mockReturnValue(of(mockRefreshResponse));

      fixture = TestBed.createComponent(ExecutiveDashboardComponent);
      component = fixture.componentInstance;
    });

    it('should create the ExecutiveDashboardComponent instance', () => {
      expect(component).toBeTruthy();
    });

    it('should fetch completeness and classification reports on init', async () => {
      fixture.detectChanges();
      await fixture.whenStable();

      expect(reportService.getCompletenessReport).toHaveBeenCalledTimes(1);
      expect(reportService.getClassificationDistribution).toHaveBeenCalledTimes(1);

      expect(component.completenessReport()).toEqual(mockCompletenessReport);
      expect(component.classificationReport()).toEqual(mockClassificationReport);
      expect(component.isLoading()).toBe(false);
    });

    it('should render executive KPI metric cards for databases, tables, columns, and classified columns', async () => {
      fixture.detectChanges();
      await fixture.whenStable();

      const compiled = fixture.nativeElement as HTMLElement;
      expect(compiled.textContent).toContain('800'); // total databases
      expect(compiled.textContent).toContain('160,000'); // total tables
      expect(compiled.textContent).toContain('5,000,000'); // total columns
      expect(compiled.textContent).toContain('42,150'); // total classified columns
      expect(compiled.textContent).toContain('84.5%'); // overall completeness
    });

    it('should render CompletenessGaugeComponent and ClassificationSunburstComponent widgets', async () => {
      fixture.detectChanges();
      await fixture.whenStable();

      const gaugeDebug = fixture.debugElement.query(By.directive(CompletenessGaugeComponent));
      expect(gaugeDebug).toBeTruthy();
      expect(gaugeDebug.componentInstance.score()).toBe(84.5);

      const sunburstDebug = fixture.debugElement.query(
        By.directive(ClassificationSunburstComponent)
      );
      expect(sunburstDebug).toBeTruthy();
      expect(sunburstDebug.componentInstance.report()).toEqual(mockClassificationReport);
    });

    it('should render database breakdown table rows with completeness percentages', async () => {
      fixture.detectChanges();
      await fixture.whenStable();

      const compiled = fixture.nativeElement as HTMLElement;
      expect(compiled.textContent).toContain('prod_orders_db');
      expect(compiled.textContent).toContain('90.63%');
      expect(compiled.textContent).toContain('analytics_dw');
      expect(compiled.textContent).toContain('80%');
    });

    it('should trigger materialized view concurrent refresh when refresh button is clicked', async () => {
      fixture.detectChanges();
      await fixture.whenStable();

      const refreshBtn = fixture.debugElement.query(By.css('[data-testid="refresh-reports-btn"]'));
      expect(refreshBtn).toBeTruthy();

      refreshBtn.nativeElement.click();
      fixture.detectChanges();
      await fixture.whenStable();

      expect(reportService.refreshMaterializedViews).toHaveBeenCalledTimes(1);
      expect(reportService.getCompletenessReport).toHaveBeenCalledTimes(2);
      expect(reportService.getClassificationDistribution).toHaveBeenCalledTimes(2);
      expect(component.refreshSuccessMessage()).toContain('Materialized views refreshed');
    });

    it('should handle service errors gracefully and display error alert', async () => {
      vi.spyOn(reportService, 'getCompletenessReport').mockReturnValue(
        throwError(() => new Error('Materialized view query failed'))
      );

      component.loadReports();
      fixture.detectChanges();
      await fixture.whenStable();

      expect(component.errorMessage()).toContain('Materialized view query failed');
      const compiled = fixture.nativeElement as HTMLElement;
      expect(compiled.textContent).toContain('Materialized view query failed');
    });

    it('should render XLSX, CSV, and JSON export buttons with exact Persian labels and invoke exportReports with xlsx', async () => {
      vi.spyOn(reportService, 'exportReports').mockReturnValue(of(new Blob(['dummy xlsx content'])));
      fixture.detectChanges();
      await fixture.whenStable();

      const xlsxBtn = fixture.debugElement.query(By.css('[data-testid="export-xlsx-btn"]'));
      const csvBtn = fixture.debugElement.query(By.css('[data-testid="export-csv-btn"]'));
      const jsonBtn = fixture.debugElement.query(By.css('[data-testid="export-json-btn"]'));

      expect(xlsxBtn).toBeTruthy();
      expect(csvBtn).toBeTruthy();
      expect(jsonBtn).toBeTruthy();

      expect(xlsxBtn.nativeElement.textContent).toContain('دانلود اکسل کامل (.xlsx)');
      expect(csvBtn.nativeElement.textContent).toContain('دانلود CSV');
      expect(jsonBtn.nativeElement.textContent).toContain('دانلود JSON');

      component.exportReport('xlsx');
      expect(reportService.exportReports).toHaveBeenCalledWith('xlsx', []);
    });

    it('should invoke exportReports with csv and json formats and pass selected connection_ids', async () => {
      vi.spyOn(reportService, 'exportReports').mockReturnValue(of(new Blob(['test content'])));
      component.selectedConnectionIds.set(new Set(['11111111-1111-1111-1111-111111111111']));

      component.exportReport('csv');
      expect(reportService.exportReports).toHaveBeenCalledWith('csv', ['11111111-1111-1111-1111-111111111111']);

      component.exportReport('json');
      expect(reportService.exportReports).toHaveBeenCalledWith('json', ['11111111-1111-1111-1111-111111111111']);
    });

    it('should trigger scoped loadReports when generateReport is clicked with selected databases', async () => {
      component.availableDatabases.set([
        { id: '11111111-1111-1111-1111-111111111111', name: 'prod_orders_db', engine_type: 'POSTGRESQL' },
      ]);
      component.toggleDatabaseFilter('11111111-1111-1111-1111-111111111111');
      expect(component.selectedConnectionIds().has('11111111-1111-1111-1111-111111111111')).toBe(true);

      const generateBtn = fixture.debugElement.query(By.css('[data-testid="generate-report-btn"]'));
      expect(generateBtn).toBeTruthy();
      expect(generateBtn.nativeElement.textContent).toContain('تولید گزارش');

      component.generateReport();
      expect(reportService.getCompletenessReport).toHaveBeenCalledWith(['11111111-1111-1111-1111-111111111111']);
      expect(reportService.getClassificationDistribution).toHaveBeenCalledWith(['11111111-1111-1111-1111-111111111111']);
      expect(fixture.debugElement.query(By.css('[data-testid="report-preview-table"]'))).toBeNull();
    });

    it('should support selecting all databases, toggling individual databases, and clearing selection', () => {
      component.availableDatabases.set([
        { id: 'db1', name: 'DB 1', engine_type: 'POSTGRESQL' },
        { id: 'db2', name: 'DB 2', engine_type: 'ORACLE' },
      ]);

      expect(component.isAllDatabasesSelected()).toBe(false);

      component.toggleSelectAllDatabases();
      expect(component.isAllDatabasesSelected()).toBe(true);
      expect(component.selectedConnectionIds().size).toBe(2);

      component.toggleDatabaseFilter('db1');
      expect(component.isAllDatabasesSelected()).toBe(false);
      expect(component.isDatabaseSelected('db1')).toBe(false);
      expect(component.isDatabaseSelected('db2')).toBe(true);

      component.clearDatabaseFilter();
      expect(component.selectedConnectionIds().size).toBe(0);
    });

    it('should support selecting databases via category tree hierarchy and handle indeterminate states', () => {
      const mockCategory = {
        id: 'cat1',
        name: 'Finance',
        databases: [{ id: 'db1', name: 'DB 1' }],
        children: [
          {
            id: 'subcat1',
            name: 'Invoicing',
            databases: [{ id: 'db2', name: 'DB 2' }],
          },
        ],
      };
      component.availableDatabases.set([
        { id: 'db1', name: 'DB 1', engine_type: 'POSTGRESQL' },
        { id: 'db2', name: 'DB 2', engine_type: 'MYSQL' },
      ]);
      component.categoryTree.set([mockCategory]);

      expect(component.isCategorySelected(mockCategory)).toBe(false);
      expect(component.isCategoryIndeterminate(mockCategory)).toBe(false);

      // Select category -> selects all child dbs (db1 and db2)
      component.toggleCategoryDatabases(mockCategory);
      expect(component.isCategorySelected(mockCategory)).toBe(true);
      expect(component.selectedConnectionIds().has('db1')).toBe(true);
      expect(component.selectedConnectionIds().has('db2')).toBe(true);

      // Unselect one db -> category becomes indeterminate
      component.toggleDatabaseFilter('db1');
      expect(component.isCategorySelected(mockCategory)).toBe(false);
      expect(component.isCategoryIndeterminate(mockCategory)).toBe(true);
    });

    it('should render helpful RTL empty state explaining Table Description and Data Owner when databaseBreakdown is empty', async () => {
      const emptyReport: CompletenessReport = {
        overall_completeness_pct: 0,
        total_databases: 0,
        total_tables: 0,
        total_columns: 0,
        database_breakdown: [],
      };
      vi.spyOn(reportService, 'getCompletenessReport').mockReturnValue(of(emptyReport));
      fixture.detectChanges();
      await fixture.whenStable();

      const emptyDebug = fixture.debugElement.query(By.css('[data-testid="completeness-empty-state"]'));
      expect(emptyDebug).toBeTruthy();
      const text = emptyDebug.nativeElement.textContent;
      expect(text).toContain('شرح مصوب جدول');
      expect(text).toContain('مالک سازمانی داده');

      const catalogLink = fixture.debugElement.query(By.css('[data-testid="goto-catalog-link"]'));
      expect(catalogLink).toBeTruthy();
      expect(catalogLink.attributes['routerLink']).toBe('/catalog');
    });

    it('should toggle excludeLowRowTables and pass to loadReports and exportReport', async () => {
      expect(component.excludeLowRowTables()).toBe(false);
      const compSpy = vi.spyOn(reportService, 'getCompletenessReport');
      const classSpy = vi.spyOn(reportService, 'getClassificationDistribution');
      const expSpy = vi.spyOn(reportService, 'exportReports');

      component.toggleExcludeLowRowTables();
      expect(component.excludeLowRowTables()).toBe(true);

      expect(compSpy).toHaveBeenCalledWith([], true);
      expect(classSpy).toHaveBeenCalledWith([], true);

      component.exportReport('xlsx');
      expect(expSpy).toHaveBeenCalledWith('xlsx', [], true);

      fixture.detectChanges();
      await fixture.whenStable();

      const checkbox = fixture.debugElement.query(By.css('[data-testid="exclude-low-row-checkbox"]'));
      expect(checkbox).toBeTruthy();
      expect(checkbox.nativeElement.checked).toBe(true);
    });

    it('should build multi-level category tree from /api/v1/categories and render assigned databases in categories tab', async () => {
      const httpMock = TestBed.inject(HttpTestingController);
      fixture.detectChanges();

      const connReq = httpMock.expectOne('/api/v1/connections');
      connReq.flush([
        { id: 'db-root', name: 'root_db', engine_type: 'POSTGRESQL', category_id: 'cat-root-leaf' },
        { id: 'db-sub', name: 'sub_db', engine_type: 'MYSQL', category_id: 'cat-leaf' },
      ]);

      const catReq = httpMock.expectOne('/api/v1/categories');
      catReq.flush([
        { id: 'cat-root', name: 'حوزه مالی', parent_id: null, status: 'ACTIVE' },
        { id: 'cat-sub', name: 'خزانه', parent_id: 'cat-root', status: 'ACTIVE' },
        { id: 'cat-leaf', name: 'تراکنش‌ها', parent_id: 'cat-sub', status: 'ACTIVE' },
        { id: 'cat-root-leaf', name: 'عمومی', parent_id: null, status: 'ACTIVE' },
      ]);

      await fixture.whenStable();

      component.activeReportTreeTab.set('categories');
      component.expandedCategoryIds.set(new Set(['cat-root', 'cat-sub', 'cat-leaf', 'cat-root-leaf']));
      fixture.detectChanges();

      const compiled = fixture.nativeElement as HTMLElement;
      expect(compiled.textContent).toContain('حوزه مالی');
      expect(compiled.textContent).toContain('خزانه');
      expect(compiled.textContent).toContain('تراکنش‌ها');
      expect(compiled.textContent).toContain('sub_db');
      expect(compiled.textContent).toContain('root_db');
    });
  });
});
