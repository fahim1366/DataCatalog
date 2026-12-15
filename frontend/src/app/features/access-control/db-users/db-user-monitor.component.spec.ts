import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { provideRouter } from '@angular/router';
import { of, throwError } from 'rxjs';
import { vi } from 'vitest';
import { DbUserMonitorComponent } from './db-user-monitor.component';
import { ConnectionService } from '../../connections/services/connection.service';
import { DbUserService } from '../services/db-user.service';
import { DatabaseConnection } from '../../connections/models/connection.models';
import { CategoryTreeNode } from '../../catalog/models/catalog.models';
import { DatabaseUserItem, DbUserMonitorResponse } from '../models/db-user.models';
import { RbacService } from '../../../core/auth/rbac.service';

describe('DbUserMonitorComponent (Hierarchical Category Tree & Clarified User Filters)', () => {
  let fixture: ComponentFixture<DbUserMonitorComponent>;
  let component: DbUserMonitorComponent;
  let connectionService: ConnectionService;
  let dbUserService: DbUserService;

  const mockConnections: DatabaseConnection[] = [
    {
      id: 'conn-1',
      name: 'Sales PG Database',
      engine_type: 'POSTGRESQL',
      host: '192.168.1.10',
      port: 5432,
      database_name: 'sales_db',
      owner: 'sales_admin',
      is_active: true,
      category_id: 'cat-1',
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    },
    {
      id: 'conn-2',
      name: 'Finance MSSQL Database',
      engine_type: 'MSSQL',
      host: '192.168.1.20',
      port: 1433,
      database_name: 'finance_db',
      owner: 'finance_admin',
      is_active: true,
      category_id: 'cat-sub-1',
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    },
    {
      id: 'conn-3',
      name: 'Unassigned MySQL DB',
      engine_type: 'MYSQL',
      host: '192.168.1.30',
      port: 3306,
      database_name: 'legacy_mysql',
      owner: 'infra_team',
      is_active: false,
      category_id: null,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    },
  ];

  const mockCategoryTree: CategoryTreeNode[] = [
    {
      id: 'cat-1',
      name: 'Commercial Division',
      description: 'Commercial operations & CRM',
      databases: [{ id: 'conn-1', name: 'Sales PG Database', engine_type: 'POSTGRESQL' }],
      tables: [],
      children: [
        {
          id: 'cat-sub-1',
          name: 'Accounting & Finance',
          description: 'Accounting ledger databases',
          databases: [{ id: 'conn-2', name: 'Finance MSSQL Database', engine_type: 'MSSQL' }],
          tables: [],
          children: [],
        },
      ],
    },
  ];

  const mockUsers: DatabaseUserItem[] = [
    {
      oid: '1001',
      username: 'app_sales_writer',
      can_login: true,
      is_superuser: false,
      can_create_db: false,
      can_create_role: false,
      member_of_roles: ['writer_role'],
      connection_limit: 50,
      valid_until: 'infinity',
      active_sessions: 3,
      description: 'کاربر سرویس فروش',
    },
    {
      oid: '1002',
      username: 'readonly_analyst',
      can_login: true,
      is_superuser: false,
      can_create_db: false,
      can_create_role: false,
      member_of_roles: ['reader_role'],
      connection_limit: 10,
      valid_until: '2027-01-01',
      active_sessions: 1,
      description: null,
    },
    {
      oid: '1003',
      username: 'etl_role_group',
      can_login: false,
      is_superuser: false,
      can_create_db: false,
      can_create_role: false,
      member_of_roles: [],
      connection_limit: -1,
      valid_until: null,
      active_sessions: 0,
      description: null,
    },
  ];

  const mockMonitorResponse: DbUserMonitorResponse = {
    connection_id: 'conn-1',
    server_host: '192.168.1.10',
    server_port: 5432,
    engine_type: 'POSTGRESQL',
    database_name: 'sales_db',
    assigned_expert_id: 'exp-1',
    assigned_expert_name: 'علی رضایی',
    assigned_at: '2026-12-13T10:00:00Z',
    users: mockUsers,
  };

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [DbUserMonitorComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: RbacService,
          useValue: {
            hasPermission: () => true,
            currentUser: () => ({ is_superadmin: true }),
          },
        },
      ],
    }).compileComponents();

    connectionService = TestBed.inject(ConnectionService);
    dbUserService = TestBed.inject(DbUserService);

    vi.spyOn(connectionService, 'getCategoryTree').mockReturnValue(of(mockCategoryTree));
    vi.spyOn(connectionService, 'getCategoryTreePage').mockReturnValue(of(mockCategoryTree as any));
    vi.spyOn(connectionService, 'getConnections').mockReturnValue(of(mockConnections));
    vi.spyOn(dbUserService, 'getDatabaseUsers').mockReturnValue(of(mockMonitorResponse));

    fixture = TestBed.createComponent(DbUserMonitorComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
  });

  it('should initialize, load categories and connections, and build hierarchical tree', () => {
    expect(component.categories().length).toBe(1);
    expect(component.connections().length).toBe(3);

    const tree = component.displayTree();
    expect(tree.length).toBe(1);
    expect(tree[0].name).toBe('Commercial Division');
    expect(tree[0].connections.length).toBe(1);
    expect(tree[0].children.length).toBe(1);
    expect(tree[0].children[0].name).toBe('Accounting & Finance');
    expect(tree[0].children[0].connections.length).toBe(1);

    // Auto-selected first PG database
    expect(component.selectedConnection()?.id).toBe('conn-1');
  });

  it('should create an uncategorized branch for databases without category assignment', () => {
    const uncat = component.uncategorizedNode();
    expect(uncat).not.toBeNull();
    expect(uncat?.id).toBe('uncategorized');
    expect(uncat?.name).toBe('پایگاه‌های داده دسته‌بندی‌نشده');
    expect(uncat?.connections.length).toBe(1);
    expect(uncat?.connections[0].id).toBe('conn-3');
  });

  it('should filter tree by unified quickTreeSearch and auto-expand matching category', () => {
    component.quickTreeSearch.set('Finance');
    expect(component.hasActiveTreeFilters()).toBe(true);

    const tree = component.displayTree();
    expect(tree.length).toBe(1);
    // Root has child that matches
    expect(tree[0].children.length).toBe(1);
    expect(tree[0].children[0].connections.length).toBe(1);
    expect(tree[0].children[0].connections[0].name).toBe('Finance MSSQL Database');

    // Auto-expanded
    expect(component.isCategoryExpanded(tree[0])).toBe(true);
    expect(component.isCategoryExpanded(tree[0].children[0])).toBe(true);

    // Uncategorized does not match 'Finance'
    expect(component.uncategorizedNode()).toBeNull();

    // Matches database_name and owner as well
    component.quickTreeSearch.set('sales_db');
    expect(component.displayTree()[0].connections.length).toBe(1);

    component.quickTreeSearch.set('infra_team');
    expect(component.displayTree().length).toBe(0);
    expect(component.uncategorizedNode()?.connections[0].id).toBe('conn-3');
  });

  it('should filter tree by Host via quickTreeSearch and Engine Type', () => {
    component.quickTreeSearch.set('192.168.1.30');
    component.filterEngineType.set('MYSQL');

    const tree = component.displayTree();
    expect(tree.length).toBe(0); // Categorized ones don't match

    const uncat = component.uncategorizedNode();
    expect(uncat).not.toBeNull();
    expect(uncat?.connections.length).toBe(1);
    expect(uncat?.connections[0].engine_type).toBe('MYSQL');
  });

  it('should clear tree filters when clearTreeFilters is invoked', () => {
    component.quickTreeSearch.set('Test');
    component.filterEngineType.set('POSTGRESQL');
    expect(component.hasActiveTreeFilters()).toBe(true);

    component.clearTreeFilters();
    expect(component.hasActiveTreeFilters()).toBe(false);
    expect(component.quickTreeSearch()).toBe('');
    expect(component.filterEngineType()).toBe('');
  });

  it('should filter out non-login roles so only can_login === true users appear in table and stats', () => {
    expect(component.users().length).toBe(3);
    expect(component.loginOnlyUsers().length).toBe(2);
    expect(component.loginOnlyUsers().every((u) => u.can_login)).toBe(true);

    // ALL (login users only)
    component.onUserFilterChange('ALL');
    expect(component.filteredUsers().length).toBe(2);
    expect(component.filteredUsers().some((u) => u.username === 'etl_role_group')).toBe(false);

    // ACTIVE (active_sessions > 0)
    component.onUserFilterChange('ACTIVE');
    expect(component.filteredUsers().length).toBe(2);

    // Stats only reflect login users
    const stats = component.userStats();
    expect(stats.total).toBe(2);
    expect(stats.activeUsers).toBe(2);
    expect(stats.activeSessions).toBe(4);
  });

  it('should paginate login users client-side', () => {
    const manyUsers: DatabaseUserItem[] = Array.from({ length: 15 }, (_, idx) => ({
      oid: String(2000 + idx),
      username: `user_${idx + 1}`,
      can_login: true,
      is_superuser: false,
      can_create_db: false,
      can_create_role: false,
      member_of_roles: [],
      connection_limit: 10,
      valid_until: 'infinity',
      active_sessions: 0,
      description: null,
    }));
    component.users.set(manyUsers);
    component.pageSize.set(10);
    component.currentPage.set(1);

    expect(component.paginatedUsers().length).toBe(10);
    expect(component.paginatedUsers()[0].username).toBe('user_1');

    component.currentPage.set(2);
    expect(component.paginatedUsers().length).toBe(5);
    expect(component.paginatedUsers()[0].username).toBe('user_11');
  });

  it('should auto-select first active connection when first connection is inactive', () => {
    const conns: DatabaseConnection[] = [
      { ...mockConnections[2], id: 'inactive-conn', is_active: false },
      { ...mockConnections[0], id: 'active-conn', is_active: true },
    ];
    vi.spyOn(connectionService, 'getConnections').mockReturnValue(of(conns));
    component.loadData();
    expect(component.selectedConnection()?.id).toBe('active-conn');
  });

  it('should render clean informational state and suppress red error alert when engine is unsupported', () => {
    const errorResponse = {
      status: 400,
      error: {
        detail: "قابلیت پایش کاربران برای موتور پایگاه داده 'CLICKHOUSE' پیاده‌سازی نشده است.",
      },
    };
    vi.spyOn(dbUserService, 'getDatabaseUsers').mockReturnValue(
      throwError(() => errorResponse)
    );

    component.loadUsers('conn-clickhouse');
    fixture.detectChanges();

    expect(component.isUnsupportedEngine()).toBe(true);
    expect(component.unsupportedEngineMessage()).toContain('پیاده‌سازی نشده است');
    expect(component.errorMessage()).toBeNull();

    // Verify DOM contains unsupported container and no error alert
    const compiled = fixture.nativeElement as HTMLElement;
    expect(compiled.querySelector('.unsupported-engine-container')).not.toBeNull();
    expect(compiled.querySelector('.alert-danger')).toBeNull();
  });

  it('should render read-only users table without actions column or mutation modals', () => {
    const compiled = fixture.nativeElement as HTMLElement;
    const headers = Array.from(compiled.querySelectorAll('table.data-table thead th')).map(
      (th) => th.textContent?.trim()
    );
    expect(headers.length).toBe(7);
    expect(headers).toContain('توضیحات');
    expect(headers).not.toContain('عملیات');
    expect(compiled.querySelector('.actions-group')).toBeNull();
    expect(compiled.querySelector('.modal-backdrop')).toBeNull();
  });

  it('should consume paginated { items, next_cursor, has_more } from /api/v1/categories/tree and lazy-load children on toggleCategory()', () => {
    const getCategoryTreePageSpy = vi
      .spyOn(connectionService, 'getCategoryTreePage')
      .mockImplementation((opts?: { parent_id?: string }) => {
        if (!opts?.parent_id) {
          return of({
            items: [
              {
                id: 'root-cat-1',
                node_type: 'category',
                name: 'Root Cat',
                parent_id: null,
                has_children: true,
                child_count: 1,
                metadata: { status: 'ACTIVE', description: 'Root', subcategories_count: 1 },
              },
            ],
            next_cursor: null,
            has_more: false,
          });
        }
        return of({
          items: [
            {
              id: 'child-cat-1',
              node_type: 'category',
              name: 'Child Cat',
              parent_id: 'root-cat-1',
              has_children: false,
              child_count: 0,
              metadata: { status: 'ACTIVE', description: 'Child', subcategories_count: 0 },
            },
          ],
          next_cursor: null,
          has_more: false,
        });
      });

    component.loadData();
    expect(component.categories().length).toBe(1);
    expect(component.categories()[0].id).toBe('root-cat-1');

    // Collapse then expand to trigger lazy-load of children
    const rootNode = component.displayTree()[0];
    component.toggleCategory(rootNode); // collapse (since root auto-expanded)
    component.toggleCategory(rootNode); // expand -> should lazy-load children

    expect(getCategoryTreePageSpy).toHaveBeenCalledWith({
      parent_id: 'root-cat-1',
      node_type: 'category',
    });
    expect(component.categories()[0].children.length).toBe(1);
    expect(component.categories()[0].children[0].name).toBe('Child Cat');
  });

  it('US1: displays server host:port, engine_type, expert & Jalali date in banner and descriptions column in table', () => {
    component.selectConnection(mockConnections[0]);
    fixture.detectChanges();

    const el: HTMLElement = fixture.nativeElement;
    expect(el.textContent).toContain('نام سرور پایگاه داده');
    expect(el.textContent).toContain('192.168.1.10:5432');
    expect(el.textContent).toContain('نوع پایگاه داده');
    expect(el.textContent).toContain('POSTGRESQL');
    expect(el.textContent).toContain('علی رضایی');
    expect(el.textContent).toContain('توضیحات');
    expect(el.textContent).toContain('کاربر سرویس فروش');
  });

  it('US2: saves inline expert assignment and Jalali date via PATCH /assignment and shows Persian alert', () => {
    const patchSpy = vi
      .spyOn(dbUserService, 'updateConnectionAssignment')
      .mockReturnValue(
        of({
          connection_id: 'conn-1',
          assigned_expert_id: null,
          assigned_expert_name: 'مهندس کریمی',
          assigned_at: '2026-12-13T00:00:00.000Z',
        })
      );

    component.selectConnection(mockConnections[0]);
    fixture.detectChanges();

    component.startEditAssignment();
    component.assignmentExpertId.set(null);
    component.assignmentExpertName.set('مهندس کریمی');
    component.assignmentJalaliDate.set('1405/09/22');
    component.saveAssignment();
    fixture.detectChanges();

    expect(patchSpy).toHaveBeenCalledWith('conn-1', {
      assigned_expert_id: null,
      assigned_expert_name: 'مهندس کریمی',
      assigned_at: '2026-12-13T00:00:00.000Z',
    });
    expect(component.successMessage()).toContain('ذخیره');
    expect(component.monitorMetadata()?.assigned_expert_name).toBe('مهندس کریمی');
  });

  it('US3: edits and saves per-user description inline via PATCH /db-users/{username}/description', () => {
    const descSpy = vi
      .spyOn(dbUserService, 'updateDbUserDescription')
      .mockReturnValue(
        of({
          connection_id: 'conn-1',
          db_username: 'app_sales_writer',
          description: 'حساب سرویس به‌روزرسانی شده',
          updated_by_id: 'admin-1',
          updated_at: '2026-12-13T12:00:00Z',
        })
      );

    component.selectConnection(mockConnections[0]);
    fixture.detectChanges();

    component.startEditDescription(mockUsers[0]);
    component.editingDescriptionText.set('حساب سرویس به‌روزرسانی شده');
    component.saveDescription(mockUsers[0]);
    fixture.detectChanges();

    expect(descSpy).toHaveBeenCalledWith(
      'conn-1',
      'app_sales_writer',
      'حساب سرویس به‌روزرسانی شده'
    );
    expect(component.users()[0].description).toBe('حساب سرویس به‌روزرسانی شده');
    expect(component.successMessage()).toContain('توضیحات');
  });
});
