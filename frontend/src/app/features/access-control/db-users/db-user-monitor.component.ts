import {
  ChangeDetectionStrategy,
  Component,
  OnInit,
  computed,
  inject,
  signal,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterModule } from '@angular/router';
import { forkJoin } from 'rxjs';
import { ConnectionService } from '../../connections/services/connection.service';
import { DatabaseConnection } from '../../connections/models/connection.models';
import { CategoryTreeNode, PaginatedTreeResponse, TreeNodeItem } from '../../catalog/models/catalog.models';
import { DbUserService } from '../services/db-user.service';
import { DatabaseUserItem, DbUserMonitorResponse } from '../models/db-user.models';
import { UserManagementService } from '../services/user-management.service';
import { UserItem } from '../models/access-control.models';
import { PaginationComponent } from '../../../shared/components/pagination/pagination.component';
import {
  formatJalaliDisplay,
  isoToJalaliInput,
  jalaliInputToIso,
  todayJalaliInput,
} from '../../../shared/utils/jalali-date.util';

export type UserFilterType = 'ALL' | 'ACTIVE';

export interface DbTreeCategoryNode {
  id: string;
  name: string;
  description?: string | null;
  connections: DatabaseConnection[];
  children: DbTreeCategoryNode[];
  hasMatchingDescendants: boolean;
  totalDatabasesCount: number;
  isUncategorized?: boolean;
}

@Component({
  selector: 'app-db-user-monitor',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterModule, PaginationComponent],
  templateUrl: './db-user-monitor.component.html',
  styleUrls: ['./db-user-monitor.component.css'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class DbUserMonitorComponent implements OnInit {
  private readonly connectionService = inject(ConnectionService);
  private readonly dbUserService = inject(DbUserService);
  private readonly userManagementService = inject(UserManagementService);
  private readonly route = inject(ActivatedRoute);

  // Notifications
  errorMessage = signal<string | null>(null);
  successMessage = signal<string | null>(null);

  // Backend state
  categories = signal<CategoryTreeNode[]>([]);
  connections = signal<DatabaseConnection[]>([]);
  isLoadingConnections = signal<boolean>(false);
  selectedConnection = signal<DatabaseConnection | null>(null);

  // Unified quick search + host/IP + engine filter
  quickTreeSearch = signal<string>('');
  hostTreeSearch = signal<string>('');
  filterEngineType = signal<string>('');

  // Tree expansion state
  expandedCategoryIds = signal<Set<string>>(new Set<string>());

  // Users list & governance metadata state
  monitorMetadata = signal<DbUserMonitorResponse | null>(null);
  users = signal<DatabaseUserItem[]>([]);
  catalogUsers = signal<UserItem[]>([]);

  // Inline Expert Assignment state (US2)
  isEditingAssignment = signal<boolean>(false);
  isSavingAssignment = signal<boolean>(false);
  assignmentExpertId = signal<string | null>(null);
  assignmentExpertName = signal<string>('');
  assignmentJalaliDate = signal<string>('');

  // Inline Per-User Description state (US3)
  editingDescriptionUsername = signal<string | null>(null);
  editingDescriptionText = signal<string>('');
  savingDescriptionUsername = signal<string | null>(null);
  isLoadingUsers = signal<boolean>(false);
  isUnsupportedEngine = signal<boolean>(false);
  unsupportedEngineMessage = signal<string | null>(null);
  userSearchQuery = signal<string>('');
  userTypeFilter = signal<UserFilterType>('ALL');
  currentPage = signal<number>(1);
  pageSize = signal<number>(10);

  // Only actual login users (can_login === true) are displayed in table and stats
  loginOnlyUsers = computed<DatabaseUserItem[]>(() => {
    return this.users().filter((u) => u.can_login === true);
  });

  // Check whether any tree filter is active
  hasActiveTreeFilters = computed<boolean>(() => {
    return Boolean(
      this.quickTreeSearch().trim() ||
        this.hostTreeSearch().trim() ||
        this.filterEngineType()
    );
  });

  // Predicate to verify if a connection matches unified quick search, host/IP, and engine filter
  matchesConnection(conn: DatabaseConnection): boolean {
    const q = this.quickTreeSearch().trim().toLowerCase();
    if (q) {
      const matchesText =
        conn.name.toLowerCase().includes(q) ||
        conn.database_name.toLowerCase().includes(q) ||
        conn.host.toLowerCase().includes(q) ||
        (conn.owner ? conn.owner.toLowerCase().includes(q) : false);
      if (!matchesText) {
        return false;
      }
    }

    const hostQ = this.hostTreeSearch().trim().toLowerCase();
    if (hostQ && !conn.host.toLowerCase().includes(hostQ)) {
      return false;
    }

    const engine = this.filterEngineType();
    if (engine && conn.engine_type.toUpperCase() !== engine.toUpperCase()) {
      return false;
    }

    return true;
  }

  // Hierarchical Category -> Subcategories -> Databases Tree
  readonly displayTree = computed<DbTreeCategoryNode[]>(() => {
    const rawCategories = this.categories();
    const allConns = this.connections();
    const activeFilters = this.hasActiveTreeFilters();
    const connMap = new Map<string, DatabaseConnection>(allConns.map((c) => [c.id, c]));

    const buildCategoryNode = (cat: CategoryTreeNode): DbTreeCategoryNode => {
      const assigned: DatabaseConnection[] = [];
      const seenIds = new Set<string>();

      if (cat.databases) {
        for (const dbInfo of cat.databases) {
          const c = connMap.get(dbInfo.id);
          if (c && !seenIds.has(c.id)) {
            seenIds.add(c.id);
            assigned.push(c);
          }
        }
      }

      for (const c of allConns) {
        if (c.category_id === cat.id && !seenIds.has(c.id)) {
          seenIds.add(c.id);
          assigned.push(c);
        }
      }

      const matchingConnections = activeFilters
        ? assigned.filter((c) => this.matchesConnection(c))
        : assigned;

      const matchingChildren: DbTreeCategoryNode[] = [];
      for (const child of cat.children || []) {
        const childNode = buildCategoryNode(child);
        if (!activeFilters || childNode.hasMatchingDescendants || childNode.connections.length > 0) {
          matchingChildren.push(childNode);
        }
      }

      const hasMatch =
        matchingConnections.length > 0 ||
        matchingChildren.some((child) => child.hasMatchingDescendants || child.connections.length > 0);

      const totalDbs =
        assigned.length +
        matchingChildren.reduce((acc, child) => acc + child.totalDatabasesCount, 0);

      return {
        id: cat.id,
        name: cat.name,
        description: cat.description,
        connections: matchingConnections,
        children: matchingChildren,
        hasMatchingDescendants: hasMatch,
        totalDatabasesCount: totalDbs,
      };
    };

    const tree: DbTreeCategoryNode[] = [];
    for (const cat of rawCategories) {
      const node = buildCategoryNode(cat);
      if (!activeFilters || node.hasMatchingDescendants || node.connections.length > 0) {
        tree.push(node);
      }
    }

    return tree;
  });

  // Automatic «پایگاه‌های داده دسته‌بندی‌نشده» branch for uncategorized databases
  readonly uncategorizedNode = computed<DbTreeCategoryNode | null>(() => {
    const rawCategories = this.categories();
    const allConns = this.connections();
    const activeFilters = this.hasActiveTreeFilters();

    const assignedIds = new Set<string>();
    const collectAssignedIds = (nodes: CategoryTreeNode[]) => {
      for (const cat of nodes) {
        if (cat.databases) {
          for (const db of cat.databases) {
            assignedIds.add(db.id);
          }
        }
        if (cat.children) {
          collectAssignedIds(cat.children);
        }
      }
    };
    collectAssignedIds(rawCategories);

    for (const c of allConns) {
      if (c.category_id) {
        assignedIds.add(c.id);
      }
    }

    const uncatConns = allConns.filter((c) => !assignedIds.has(c.id));
    if (uncatConns.length === 0) return null;

    const matchingUncat = activeFilters
      ? uncatConns.filter((c) => this.matchesConnection(c))
      : uncatConns;

    if (activeFilters && matchingUncat.length === 0) {
      return null;
    }

    return {
      id: 'uncategorized',
      name: 'پایگاه‌های داده دسته‌بندی‌نشده',
      description: 'پایگاه‌های داده‌ای که به هیچ دسته‌بندی موضوعی منتسب نشده‌اند',
      connections: matchingUncat,
      children: [],
      hasMatchingDescendants: matchingUncat.length > 0,
      totalDatabasesCount: uncatConns.length,
      isUncategorized: true,
    };
  });

  // Total matching databases count across visible tree
  totalFilteredDatabasesCount = computed<number>(() => {
    const tree = this.displayTree();
    const uncat = this.uncategorizedNode();
    let sum = 0;
    const countConns = (node: DbTreeCategoryNode) => {
      sum += node.connections.length;
      for (const ch of node.children) {
        countConns(ch);
      }
    };
    for (const root of tree) {
      countConns(root);
    }
    if (uncat) {
      sum += uncat.connections.length;
    }
    return sum;
  });

  // Determines whether a category node should be expanded (auto-expanded when searching)
  isCategoryExpanded(node: DbTreeCategoryNode): boolean {
    if (this.hasActiveTreeFilters()) {
      return node.hasMatchingDescendants || node.connections.length > 0;
    }
    return this.expandedCategoryIds().has(node.id);
  }

  // Toggles expand/collapse state for a category node and lazy-loads children if needed
  toggleCategory(node: DbTreeCategoryNode, event?: Event): void {
    if (event) event.stopPropagation();
    const currentlyExpanded = this.isCategoryExpanded(node);
    const next = new Set(this.expandedCategoryIds());
    if (currentlyExpanded) {
      next.delete(node.id);
    } else {
      next.add(node.id);
      if (!node.isUncategorized && node.children.length === 0) {
        const target = this.findCategoryById(this.categories(), node.id);
        if (target && (target.has_children || (target.children_count ?? 0) > 0) && target.children.length === 0) {
          this.connectionService
            .getCategoryTreePage({ parent_id: node.id, node_type: 'category' })
            .subscribe({
              next: (res: PaginatedTreeResponse) => {
                const childNodes = (res.items || []).map((item) => this.mapTreeItemToCategoryNode(item));
                this.categories.update((cats) => this.attachChildrenToCategory(cats, node.id, childNodes));
              },
              error: () => {},
            });
        }
      }
    }
    this.expandedCategoryIds.set(next);
  }

  private mapTreeItemToCategoryNode(item: TreeNodeItem): CategoryTreeNode {
    return {
      id: item.id,
      name: item.name,
      description: item.metadata?.['description'] ?? null,
      parent_id: item.parent_id ?? null,
      status: item.metadata?.['status'] ?? 'ACTIVE',
      assigned_tables_count: item.metadata?.['assigned_tables_count'] ?? 0,
      children_count: item.metadata?.['subcategories_count'] ?? item.child_count,
      has_children: item.has_children,
      child_count: item.child_count,
      tables: [],
      databases: [],
      children: [],
    };
  }

  private findCategoryById(nodes: CategoryTreeNode[], id: string): CategoryTreeNode | null {
    for (const node of nodes) {
      if (node.id === id) return node;
      if (node.children?.length) {
        const found = this.findCategoryById(node.children, id);
        if (found) return found;
      }
    }
    return null;
  }

  private attachChildrenToCategory(
    nodes: CategoryTreeNode[],
    parentId: string,
    children: CategoryTreeNode[]
  ): CategoryTreeNode[] {
    return nodes.map((node) => {
      if (node.id === parentId) {
        return { ...node, children };
      }
      if (node.children?.length) {
        return {
          ...node,
          children: this.attachChildrenToCategory(node.children, parentId, children),
        };
      }
      return node;
    });
  }

  // Resets tree search and engine filters
  clearTreeFilters(): void {
    this.quickTreeSearch.set('');
    this.hostTreeSearch.set('');
    this.filterEngineType.set('');
  }

  // Filtered login users list
  filteredUsers = computed<DatabaseUserItem[]>(() => {
    const query = this.userSearchQuery().trim().toLowerCase();
    const filter = this.userTypeFilter();
    let list = this.loginOnlyUsers();

    if (filter === 'ACTIVE') {
      list = list.filter((u) => (u.active_sessions || 0) > 0);
    }

    if (query) {
      list = list.filter(
        (u) =>
          u.username.toLowerCase().includes(query) ||
          u.member_of_roles.some((r) => r.toLowerCase().includes(query))
      );
    }

    return list;
  });

  // Paginated slice of filteredUsers
  paginatedUsers = computed<DatabaseUserItem[]>(() => {
    const list = this.filteredUsers();
    const size = this.pageSize();
    const totalPages = Math.max(1, Math.ceil(list.length / size));
    const safePage = Math.min(Math.max(1, this.currentPage()), totalPages);
    const start = (safePage - 1) * size;
    return list.slice(start, start + size);
  });

  // Counts for summary pills (login users only)
  userStats = computed(() => {
    const loginUsers = this.loginOnlyUsers();
    return {
      total: loginUsers.length,
      activeUsers: loginUsers.filter((u) => (u.active_sessions || 0) > 0).length,
      activeSessions: loginUsers.reduce((acc, u) => acc + (u.active_sessions || 0), 0),
    };
  });

  onUserSearchChange(val: string): void {
    this.userSearchQuery.set(val);
    this.currentPage.set(1);
  }

  onUserFilterChange(filter: UserFilterType): void {
    this.userTypeFilter.set(filter);
    this.currentPage.set(1);
  }

  onPageSizeChange(newSize: number): void {
    this.pageSize.set(newSize);
    this.currentPage.set(1);
  }

  ngOnInit(): void {
    this.loadData();
    this.loadCatalogUsers();
  }

  loadCatalogUsers(): void {
    this.userManagementService.getUsers({ page: 1, page_size: 100, status: 'ACTIVE' }).subscribe({
      next: (res) => this.catalogUsers.set(res?.items || []),
      error: () => {},
    });
  }

  loadData(): void {
    this.isLoadingConnections.set(true);
    forkJoin({
      categoriesRes: this.connectionService.getCategoryTreePage(),
      connections: this.connectionService.getConnections(),
    }).subscribe({
      next: ({ categoriesRes, connections }) => {
        const categories = Array.isArray(categoriesRes)
          ? categoriesRes
          : (categoriesRes?.items || []).map((item) => this.mapTreeItemToCategoryNode(item));
        this.categories.set(categories);
        this.connections.set(connections);
        this.isLoadingConnections.set(false);

        // Auto-expand all top-level categories and uncategorized branch initially
        const initialExpanded = new Set<string>();
        categories.forEach((c) => initialExpanded.add(c.id));
        initialExpanded.add('uncategorized');
        this.expandedCategoryIds.set(initialExpanded);

        // Check if query param specifies connectionId
        const targetId = this.route.snapshot.queryParams['connectionId'];
        if (targetId) {
          const match = connections.find((c) => c.id === targetId);
          if (match) {
            this.selectConnection(match);
            return;
          }
        }

        // Auto-select first active connection or fallback to first
        if (connections.length > 0) {
          const autoConn = connections.find((c) => c.is_active) || connections[0];
          this.selectConnection(autoConn);
        }
      },
      error: (err) => {
        this.isLoadingConnections.set(false);
        this.showError('خطا در دریافت ساختار دسته‌بندی‌ها و پایگاه‌های داده: ' + (err.error?.detail || err.message));
      },
    });
  }

  selectConnection(conn: DatabaseConnection): void {
    this.selectedConnection.set(conn);
    this.loadUsers(conn.id);
  }

  loadUsers(connectionId: string): void {
    this.isLoadingUsers.set(true);
    this.monitorMetadata.set(null);
    this.users.set([]);
    this.currentPage.set(1);
    this.isUnsupportedEngine.set(false);
    this.unsupportedEngineMessage.set(null);
    this.errorMessage.set(null);
    this.isEditingAssignment.set(false);

    this.dbUserService.getDatabaseUsers(connectionId).subscribe({
      next: (res) => {
        this.monitorMetadata.set(res);
        this.users.set(res.users || []);
        this.isLoadingUsers.set(false);
      },
      error: (err) => {
        this.isLoadingUsers.set(false);
        const detail: string = err.error?.detail || err.message || '';
        // If database engine does not support live DB-user management, display informational card instead of red error alert
        if (
          err.status === 400 &&
          (detail.includes('پیاده‌سازی نشده') ||
           detail.includes('پیادهسازی نشده') ||
           detail.includes('پیاده سازی نشده'))
        ) {
          this.isUnsupportedEngine.set(true);
          this.unsupportedEngineMessage.set(detail);
        } else {
          this.showError('خطا در دریافت لیست کاربران پایگاه داده: ' + detail);
        }
      },
    });
  }

  refreshCurrentUsers(): void {
    const conn = this.selectedConnection();
    if (conn) {
      this.loadUsers(conn.id);
    }
  }

  formatJalali(isoString: string | null | undefined): string {
    return formatJalaliDisplay(isoString) || '—';
  }

  formatDate(dateStr: string | null): string {
    if (!dateStr || dateStr.toLowerCase() === 'infinity') {
      return 'نامحدود (دائمی)';
    }
    try {
      const d = new Date(dateStr);
      if (isNaN(d.getTime())) return dateStr;
      return new Intl.DateTimeFormat('fa-IR', {
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      }).format(d);
    } catch {
      return dateStr;
    }
  }

  startEditAssignment(): void {
    const meta = this.monitorMetadata();
    const conn = this.selectedConnection();
    const expertId = meta?.assigned_expert_id ?? null;
    const expertName = meta?.assigned_expert_name ?? '';
    const assignedAt = meta?.assigned_at ?? null;

    if (!conn) return;
    this.assignmentExpertId.set(expertId);
    this.assignmentExpertName.set(expertName);
    this.assignmentJalaliDate.set(assignedAt ? isoToJalaliInput(assignedAt) : todayJalaliInput());
    this.isEditingAssignment.set(true);
  }

  cancelEditAssignment(): void {
    this.isEditingAssignment.set(false);
  }

  onCatalogExpertSelect(userId: string): void {
    if (!userId) {
      this.assignmentExpertId.set(null);
      return;
    }
    const found = this.catalogUsers().find((u) => u.id === userId);
    this.assignmentExpertId.set(userId);
    if (found) {
      this.assignmentExpertName.set((found.full_name || found.username).trim());
    }
  }

  onExpertNameInput(name: string): void {
    this.assignmentExpertName.set(name);
    const currentId = this.assignmentExpertId();
    if (currentId) {
      const found = this.catalogUsers().find((u) => u.id === currentId);
      const expected = found ? (found.full_name || found.username).trim() : '';
      if (name.trim() !== expected) {
        this.assignmentExpertId.set(null);
      }
    }
  }

  setTodayJalali(): void {
    this.assignmentJalaliDate.set(todayJalaliInput());
  }

  saveAssignment(): void {
    const conn = this.selectedConnection();
    if (!conn || this.isSavingAssignment()) return;

    const trimmedName = this.assignmentExpertName().trim();
    const expertId = this.assignmentExpertId();
    const dateInput = this.assignmentJalaliDate().trim();

    let assignedAtIso: string | null = null;
    if (expertId || trimmedName) {
      if (dateInput) {
        assignedAtIso = jalaliInputToIso(dateInput);
        if (!assignedAtIso) {
          this.showError('فرمت تاریخ شمسی نامعتبر است. لطفاً تاریخ را به صورت YYYY/MM/DD وارد کنید.');
          return;
        }
      }
    }

    this.isSavingAssignment.set(true);
    this.dbUserService
      .updateConnectionAssignment(conn.id, {
        assigned_expert_id: expertId,
        assigned_expert_name: trimmedName || null,
        assigned_at: assignedAtIso,
      })
      .subscribe({
        next: (res) => {
          this.isSavingAssignment.set(false);
          this.isEditingAssignment.set(false);
          this.monitorMetadata.update((prev) =>
            prev
              ? {
                  ...prev,
                  assigned_expert_id: res.assigned_expert_id,
                  assigned_expert_name: res.assigned_expert_name,
                  assigned_at: res.assigned_at,
                }
              : prev
          );
          this.showSuccess('اطلاعات کارشناس مسئول پایگاه داده با موفقیت ذخیره شد.');
        },
        error: (err) => {
          this.isSavingAssignment.set(false);
          this.showError('خطا در ذخیره اطلاعات کارشناس مسئول: ' + (err.error?.detail || err.message));
        },
      });
  }

  clearAssignment(): void {
    this.assignmentExpertId.set(null);
    this.assignmentExpertName.set('');
    this.assignmentJalaliDate.set('');
    this.saveAssignment();
  }

  startEditDescription(user: DatabaseUserItem): void {
    this.editingDescriptionUsername.set(user.username);
    this.editingDescriptionText.set(user.description ?? '');
  }

  cancelEditDescription(): void {
    this.editingDescriptionUsername.set(null);
    this.editingDescriptionText.set('');
  }

  saveDescription(user: DatabaseUserItem): void {
    const conn = this.selectedConnection();
    if (!conn || this.savingDescriptionUsername()) return;

    const textVal = this.editingDescriptionText().trim();
    const payloadDesc = textVal.length > 0 ? textVal : null;

    this.savingDescriptionUsername.set(user.username);
    this.dbUserService
      .updateDbUserDescription(conn.id, user.username, payloadDesc)
      .subscribe({
        next: (res) => {
          this.savingDescriptionUsername.set(null);
          this.editingDescriptionUsername.set(null);
          this.users.update((list) =>
            list.map((u) =>
              u.username === user.username ? { ...u, description: res.description } : u
            )
          );
          this.showSuccess(`توضیحات کاربر '${user.username}' با موفقیت ذخیره شد.`);
        },
        error: (err) => {
          this.savingDescriptionUsername.set(null);
          this.showError('خطا در ذخیره توضیحات کاربر: ' + (err.error?.detail || err.message));
        },
      });
  }

  private showSuccess(msg: string): void {
    this.successMessage.set(msg);
    setTimeout(() => this.successMessage.set(null), 5000);
  }

  private showError(msg: string): void {
    this.errorMessage.set(msg);
    setTimeout(() => this.errorMessage.set(null), 8000);
  }
}
