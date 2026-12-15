import {
  ChangeDetectionStrategy,
  Component,
  OnInit,
  WritableSignal,
  computed,
  inject,
  signal,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { HttpClient } from '@angular/common/http';
import { ScrollingModule } from '@angular/cdk/scrolling';
import { CatalogStore } from './stores/catalog.store';
import {
  CatalogObjectItem,
  CatalogObjectsResponse,
  CategoryTreeNode,
  ChangeLogItem,
  ColumnItem,
  PhysicalDatabaseNode,
  SearchHit,
  TableDetail,
  mapTreeItemsToCategoryNodes,
} from './models/catalog.models';
import { InlineDescEditorComponent } from './components/inline-desc-editor/inline-desc-editor.component';
import { DriftBannerComponent } from '../drift/drift-banner.component';
import { DriftResolutionDialogComponent } from '../drift/drift-resolution-dialog.component';
import { TableStatisticsChartComponent } from './table-statistics-chart.component';
import { AiCopilotDrawerComponent } from './components/ai-copilot-drawer/ai-copilot-drawer.component';
import { HasPermissionDirective } from '../../core/directives/has-permission.directive';
import { RbacService } from '../../core/auth/rbac.service';
import { SyncJobService } from '../../core/services/sync-job.service';
import { ActivatedRoute, RouterModule } from '@angular/router';

@Component({
  selector: 'app-catalog-explorer',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    RouterModule,
    ScrollingModule,
    InlineDescEditorComponent,
    DriftBannerComponent,
    DriftResolutionDialogComponent,
    TableStatisticsChartComponent,
    AiCopilotDrawerComponent,
    HasPermissionDirective,
  ],
  templateUrl: './catalog-explorer.component.html',
  styleUrls: ['./catalog-explorer.component.css'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class CatalogExplorerComponent implements OnInit {
  readonly store = inject(CatalogStore);
  readonly rbac = inject(RbacService);
  readonly syncJobService = inject(SyncJobService);
  private readonly http = inject(HttpClient);
  private readonly route = inject(ActivatedRoute, { optional: true });

  // Search & Filter State
  searchQuery = '';
  selectedDatabase = '';
  selectedSchema = '';
  selectedClassification = '';
  selectedStatus = '';
  selectedCategory = '';
  missingDescriptionsOnly = signal<boolean>(false);
  selectedSortBy = signal<string>('row_count_desc');
  hideLowRowTables = signal<boolean>(false);

  // Advanced Tree Filtering State
  readonly dbSearchFilter = signal<string>('');
  readonly dbHostFilter = signal<string>('');
  readonly dbEngineFilter = signal<string>('');
  readonly dbOwnerFilter = signal<string>('');

  // Trees State
  activeTreeTab = signal<'physical' | 'category'>('physical');
  physicalTree = signal<PhysicalDatabaseNode[]>([]);
  categoryTree = signal<CategoryTreeNode[]>([]);
  isTreeLoading = signal<boolean>(false);
  isSidebarExpanded = signal<boolean>(true);
  readonly expandedPhysicalNodeIds = signal<Set<string>>(new Set());
  readonly expandedCategoryNodeIds = signal<Set<string>>(new Set());
  private readonly loadedCategoryNodeIds = new Set<string>();
  private readonly loadingCategoryNodeIds = new Set<string>();

  // Filtered physical database tree based on search & filter criteria
  readonly filteredPhysicalTree = computed<PhysicalDatabaseNode[]>(() => {
    const term = this.dbSearchFilter().trim().toLowerCase();
    const hostTerm = this.dbHostFilter().trim().toLowerCase();
    const engineTerm = this.dbEngineFilter().trim().toUpperCase();
    const ownerTerm = this.dbOwnerFilter().trim().toLowerCase();

    return this.physicalTree().filter((conn) => {
      if (term) {
        const matchesName = (conn.name || '').toLowerCase().includes(term);
        const matchesDb = (conn.database_name || '').toLowerCase().includes(term);
        if (!matchesName && !matchesDb) return false;
      }
      if (hostTerm) {
        if (!conn.host || !conn.host.toLowerCase().includes(hostTerm)) return false;
      }
      if (engineTerm) {
        if (!conn.engine_type || conn.engine_type.toUpperCase() !== engineTerm) return false;
      }
      if (ownerTerm) {
        if (!conn.owner || !conn.owner.toLowerCase().includes(ownerTerm)) return false;
      }
      return true;
    });
  });

  clearDbFilters(): void {
    this.dbSearchFilter.set('');
    this.dbHostFilter.set('');
    this.dbEngineFilter.set('');
    this.dbOwnerFilter.set('');
  }

  // 5 Dedicated Object Tabs State
  readonly activeObjectTab = signal<'tables' | 'views' | 'indexes' | 'procedures' | 'functions'>('tables');
  readonly catalogObjects = signal<CatalogObjectsResponse | null>(null);
  readonly isLoadingObjects = signal<boolean>(false);

  readonly objectCounts = computed(() => {
    const objs = this.catalogObjects();
    return {
      tables: objs?.counts?.tables ?? this.store.searchHits().length,
      views: objs?.counts?.views ?? 0,
      indexes: objs?.counts?.indexes ?? 0,
      procedures: objs?.counts?.procedures ?? 0,
      functions: objs?.counts?.functions ?? 0,
    };
  });

  // Multi-selection for bulk tagging
  selectedTableIds = signal<Set<string>>(new Set());

  // Table Detail Inspector Drawer
  selectedTable = signal<TableDetail | null>(null);
  readonly sortedTableColumns = computed<ColumnItem[]>(() =>
    [...(this.selectedTable()?.columns ?? [])].sort((a, b) => a.ordinal_position - b.ordinal_position)
  );
  selectedTableId = signal<string | null>(null);
  activeInspectorTab = signal<'columns' | 'metadata' | 'indexes' | 'history' | 'statistics'>('columns');
  isInspectorLoading = signal<boolean>(false);
  isGeneratingAi = signal<boolean>(false);
  aiGenerationError = signal<string | null>(null);
  savingColumnIds = signal<Set<string>>(new Set());
  columnSaveErrors = signal<Record<string, string>>({});
  columnSaveSuccessIds = signal<Set<string>>(new Set());
  tableHistory = signal<ChangeLogItem[]>([]);
  showDriftResolution = signal<boolean>(false);
  readonly showAiCopilot = signal<boolean>(false);

  // Table Inspector Indexes (filtered specifically for selectedTable().id)
  readonly tableSpecificIndexes = signal<CatalogObjectItem[] | null>(null);

  readonly tableIndexes = computed<CatalogObjectItem[]>(() => {
    const tbl = this.selectedTable();
    if (!tbl) return [];

    const specific = this.tableSpecificIndexes();
    if (specific !== null) {
      return specific;
    }

    const allIndexes = this.catalogObjects()?.indexes || [];
    return allIndexes.filter((idx) => {
      const idxTableId = idx.details?.['table_id'];
      if (idxTableId) {
        return idxTableId === tbl.id;
      }
      return idx.table_name === tbl.name;
    });
  });

  openDriftResolution(): void {
    this.showDriftResolution.set(true);
  }

  onDriftResolved(): void {
    const tid = this.selectedTableId();
    if (tid) {
      this.inspectTable(tid);
    }
  }

  onCopilotSelectTable(tableId: string): void {
    this.showAiCopilot.set(false);
    void this.inspectTable(tableId);
  }

  // Toast Notification
  toastMessage = signal<string | null>(null);
  toastType = signal<'success' | 'error' | 'info'>('success');
  toastSyncLink = signal<boolean>(false);

  // Inline Owner Editor
  isEditingOwner = signal<boolean>(false);
  editOwnerValue = signal<string>('');

  // Computed Selection
  hasSelectedTables = computed(() => this.selectedTableIds().size > 0);
  selectedCount = computed(() => this.selectedTableIds().size);

  // 4-Card Scope KPI Strip (Card 1 dynamically reflects active object tab)
  readonly activeScopeKpi = computed(() => {
    const tab = this.activeObjectTab();
    const objs = this.catalogObjects();
    switch (tab) {
      case 'views':
        return {
          label: 'تعداد کل نماها',
          count: objs?.views?.length ?? this.objectCounts().views,
          icon: 'pi pi-eye',
        };
      case 'indexes':
        return {
          label: 'تعداد کل ایندکس‌ها',
          count: objs?.indexes?.length ?? this.objectCounts().indexes,
          icon: 'pi pi-bolt',
        };
      case 'procedures':
        return {
          label: 'تعداد کل روال‌های ذخیره',
          count: objs?.procedures?.length ?? this.objectCounts().procedures,
          icon: 'pi pi-cog',
        };
      case 'functions':
        return {
          label: 'تعداد کل توابع',
          count: objs?.functions?.length ?? this.objectCounts().functions,
          icon: 'pi pi-code',
        };
      case 'tables':
      default:
        return {
          label: 'تعداد کل جداول',
          count: this.objectCounts().tables,
          icon: 'pi pi-table',
        };
    }
  });

  readonly kpiDynamicLabel = computed(() => this.activeScopeKpi().label);
  readonly kpiDynamicCount = computed(() => this.activeScopeKpi().count);
  readonly kpiDynamicIcon = computed(() => this.activeScopeKpi().icon);
  readonly kpiTotalTables = computed(() => this.store.searchHits().length);

  readonly kpiDocumentedPct = computed(() => {
    const hits = this.store.searchHits();
    if (hits.length === 0) return 0;
    const docCount = hits.filter(
      (h) => Boolean(h.approved_description?.trim() || h.source_description?.trim())
    ).length;
    return Math.round((docCount / hits.length) * 100);
  });

  readonly kpiSensitiveColumnsCount = computed(() => {
    const hits = this.store.searchHits();
    return hits.filter(
      (h) =>
        h.classification_level === 'PII' ||
        h.classification_level === 'CONFIDENTIAL' ||
        h.tags?.some((t) => {
          const lower = (t.name || '').toLowerCase();
          return lower.includes('pii') || lower.includes('confidential') || lower.includes('محرمانه');
        })
    ).length;
  });

  readonly kpiDriftCount = computed(() => {
    return this.store.searchHits().filter((h) => Boolean(h.description_drift_detected)).length;
  });

  ngOnInit(): void {
    // 1. Initial Catalog Load
    this.executeSearch();

    // 2. Query Params Sync (e.g. from top global search bar)
    if (this.route) {
      this.route.queryParams.subscribe((params) => {
        const q = params['q'];
        if (q !== undefined && q !== this.searchQuery) {
          this.searchQuery = q;
          this.executeSearch();
        }
      });
    }

    // 3. Load Hierarchy Trees
    this.loadTrees();

    // 4. Load Scope Catalog Objects
    this.loadCatalogObjects();
  }

  async loadCatalogObjects(): Promise<void> {
    this.isLoadingObjects.set(true);
    try {
      const res = await this.store.getCatalogObjects({
        database: this.selectedDatabase || undefined,
        schema: this.selectedSchema || undefined,
      });
      this.catalogObjects.set(res);
    } catch {
      // Handled gracefully
    } finally {
      this.isLoadingObjects.set(false);
    }
  }

  setActiveObjectTab(tab: 'tables' | 'views' | 'indexes' | 'procedures' | 'functions'): void {
    this.activeObjectTab.set(tab);
  }

  triggerDatabaseSync(conn: PhysicalDatabaseNode, event: MouseEvent): void {
    event.stopPropagation();
    this.syncJobService.triggerSync(conn.id).subscribe({
      next: () => {
        this.toastSyncLink.set(true);
        this.showToast(`همگام‌سازی متادیتا برای پایگاه داده «${conn.name}» آغاز شد.`, 'success');
      },
      error: (err: unknown) => {
        this.toastSyncLink.set(false);
        const msg = err instanceof Error ? err.message : `خطا در آغاز همگام‌سازی پایگاه داده «${conn.name}»`;
        this.showToast(msg, 'error');
      },
    });
  }

  navigateToAll(): void {
    this.selectedDatabase = '';
    this.selectedSchema = '';
    this.executeSearch();
  }

  navigateToDatabase(dbName: string): void {
    this.selectedDatabase = dbName;
    this.selectedSchema = '';
    this.executeSearch();
  }

  getDisplayDescription(hit: SearchHit): {
    primaryText: string;
    origin: 'approved' | 'source' | 'none';
    secondaryText?: string;
    secondaryOrigin?: 'approved' | 'source';
  } {
    const app = hit.approved_description?.trim();
    const src = hit.source_description?.trim();

    if (app && src) {
      return {
        primaryText: app,
        origin: 'approved',
        secondaryText: src,
        secondaryOrigin: 'source',
      };
    }
    if (app) {
      return { primaryText: app, origin: 'approved' };
    }
    if (src) {
      return { primaryText: src, origin: 'source' };
    }
    return { primaryText: 'بدون توضیحات ثبت شده', origin: 'none' };
  }

  executeSearch(): void {
    const filters = {
      database: this.selectedDatabase || undefined,
      schema: this.selectedSchema || undefined,
      classification: this.selectedClassification || undefined,
      status: this.selectedStatus || undefined,
      category: this.selectedCategory || undefined,
      missing_descriptions_only: this.missingDescriptionsOnly() || undefined,
      sort_by: this.selectedSortBy(),
      min_rows: this.hideLowRowTables() ? 10 : undefined,
    };
    this.store.search(this.searchQuery, true, filters).catch(() => {
      this.showToast('خطا در برقراری ارتباط با سرور متادیتا', 'error');
    });
    this.loadCatalogObjects();
  }

  toggleMissingDescriptionsOnly(): void {
    this.missingDescriptionsOnly.update((v) => !v);
    this.executeSearch();
  }

  toggleHideLowRowTables(): void {
    this.hideLowRowTables.update((v) => !v);
    this.executeSearch();
  }

  onSortChange(sortBy: string): void {
    this.selectedSortBy.set(sortBy);
    this.executeSearch();
  }

  isTableEmpty(hit: SearchHit): boolean {
    return (hit.row_count_estimate || 0) === 0;
  }

  isTableLowRow(hit: SearchHit): boolean {
    const c = hit.row_count_estimate || 0;
    return c >= 1 && c < 10;
  }

  resetFilters(): void {
    this.searchQuery = '';
    this.selectedDatabase = '';
    this.selectedSchema = '';
    this.selectedClassification = '';
    this.selectedStatus = '';
    this.selectedCategory = '';
    this.missingDescriptionsOnly.set(false);
    this.hideLowRowTables.set(false);
    this.selectedSortBy.set('row_count_desc');
    this.executeSearch();
  }

  clearSelection(): void {
    this.selectedTableIds.set(new Set());
  }

  async loadTrees(): Promise<void> {
    this.isTreeLoading.set(true);
    this.loadedCategoryNodeIds.clear();
    try {
      const [phys, cat] = await Promise.all([
        this.store.getPhysicalTree(),
        this.store.getCategoryTree(),
      ]);
      this.physicalTree.set(phys);
      this.categoryTree.set(cat);
    } catch {
      // Ignored or handled gracefully
    } finally {
      this.isTreeLoading.set(false);
    }
  }

  // Tree Expand / Collapse Helpers
  hasPhysicalChildren(conn: PhysicalDatabaseNode): boolean {
    return Boolean(conn.schemas && conn.schemas.length > 0);
  }

  hasCategoryChildren(cat: CategoryTreeNode): boolean {
    return Boolean(
      cat.has_children ||
        (cat.child_count && cat.child_count > 0) ||
        (cat.databases && cat.databases.length > 0) ||
        (cat.tables && cat.tables.length > 0) ||
        (cat.children && cat.children.length > 0)
    );
  }

  private needsCategoryLoad(node: CategoryTreeNode): boolean {
    return (
      Boolean(node.has_children || (node.child_count && node.child_count > 0)) &&
      !this.loadedCategoryNodeIds.has(node.id) &&
      !this.loadingCategoryNodeIds.has(node.id) &&
      (node.children?.length ?? 0) === 0 &&
      (node.tables?.length ?? 0) === 0 &&
      (node.databases?.length ?? 0) === 0
    );
  }

  private findCategoryNode(nodes: CategoryTreeNode[], id: string): CategoryTreeNode | null {
    for (const node of nodes) {
      if (node.id === id) return node;
      if (node.children?.length) {
        const found = this.findCategoryNode(node.children, id);
        if (found) return found;
      }
    }
    return null;
  }

  private updateCategoryNodeInTree(
    nodes: CategoryTreeNode[],
    id: string,
    updater: (node: CategoryTreeNode) => CategoryTreeNode
  ): CategoryTreeNode[] {
    return nodes.map((node) => {
      if (node.id === id) {
        return updater(node);
      }
      if (node.children?.length) {
        return {
          ...node,
          children: this.updateCategoryNodeInTree(node.children, id, updater),
        };
      }
      return node;
    });
  }

  private async loadCategoryNodeChildren(categoryId: string, expandChildCategories: boolean = false): Promise<void> {
    if (this.loadedCategoryNodeIds.has(categoryId) || this.loadingCategoryNodeIds.has(categoryId)) {
      return;
    }
    this.loadingCategoryNodeIds.add(categoryId);
    try {
      const [catRes, itemsRes] = await Promise.all([
        this.store.getCategoryTreeChildren(categoryId, 'category'),
        this.store.getCategoryTreeChildren(categoryId, 'items'),
      ]);
      const childCategories = mapTreeItemsToCategoryNodes(catRes.items || []);
      const assignedDatabases: NonNullable<CategoryTreeNode['databases']> = [];
      const assignedTables: CategoryTreeNode['tables'] = [];

      for (const item of itemsRes.items || []) {
        if (item.node_type === 'database') {
          assignedDatabases.push({
            id: item.id,
            name: item.name,
            database_name: item.metadata?.['database_name'] ?? item.name,
            engine_type: item.metadata?.['engine_type'] ?? '',
          });
        } else if (item.node_type === 'table') {
          assignedTables.push({
            id: item.id,
            name: item.name,
            schema_name: item.metadata?.['schema_name'],
            database_name: item.metadata?.['connection_name'],
            row_count_estimate: item.metadata?.['row_count_estimate'],
          });
        }
      }

      this.loadedCategoryNodeIds.add(categoryId);
      this.categoryTree.update((tree) =>
        this.updateCategoryNodeInTree(tree, categoryId, (node) => ({
          ...node,
          children: childCategories,
          databases: assignedDatabases,
          tables: assignedTables,
        }))
      );

      if (expandChildCategories && childCategories.length > 0) {
        const toExpand = childCategories.filter((c) => this.hasCategoryChildren(c)).map((c) => c.id);
        if (toExpand.length > 0) {
          this.expandedCategoryNodeIds.update((prev) => {
            const next = new Set(prev);
            for (const cid of toExpand) next.add(cid);
            return next;
          });
          await Promise.all(
            childCategories
              .filter((c) => this.needsCategoryLoad(c))
              .map((c) => this.loadCategoryNodeChildren(c.id, true))
          );
        }
      }
    } catch {
      // Handled gracefully
    } finally {
      this.loadingCategoryNodeIds.delete(categoryId);
    }
  }

  isPhysicalNodeExpanded(id: string): boolean {
    return this.expandedPhysicalNodeIds().has(id);
  }

  isCategoryNodeExpanded(id: string): boolean {
    return this.expandedCategoryNodeIds().has(id);
  }

  togglePhysicalNode(id: string, event?: Event): void {
    this.toggleNodeInSet(this.expandedPhysicalNodeIds, id, event);
  }

  toggleCategoryNode(id: string, event?: Event): void {
    this.toggleNodeInSet(this.expandedCategoryNodeIds, id, event);
    if (this.expandedCategoryNodeIds().has(id)) {
      const node = this.findCategoryNode(this.categoryTree(), id);
      if (node && this.needsCategoryLoad(node)) {
        void this.loadCategoryNodeChildren(id);
      }
    }
  }

  expandAllTreeNodes(): void {
    if (this.activeTreeTab() === 'physical') {
      const ids = this.filteredPhysicalTree()
        .filter((conn) => this.hasPhysicalChildren(conn))
        .map((conn) => conn.id);
      this.expandedPhysicalNodeIds.set(new Set(ids));
      return;
    }

    const ids = new Set<string>();
    const toLoad: string[] = [];
    const collect = (nodes: CategoryTreeNode[]) => {
      for (const node of nodes) {
        if (this.hasCategoryChildren(node)) {
          ids.add(node.id);
          if (this.needsCategoryLoad(node)) {
            toLoad.push(node.id);
          }
        }
        if (node.children && node.children.length > 0) {
          collect(node.children);
        }
      }
    };
    collect(this.categoryTree());
    this.expandedCategoryNodeIds.set(ids);
    for (const id of toLoad) {
      void this.loadCategoryNodeChildren(id, true);
    }
  }

  collapseAllTreeNodes(): void {
    if (this.activeTreeTab() === 'physical') {
      this.expandedPhysicalNodeIds.set(new Set());
    } else {
      this.expandedCategoryNodeIds.set(new Set());
    }
  }

  private toggleNodeInSet(state: WritableSignal<Set<string>>, id: string, event?: Event): void {
    event?.stopPropagation();
    state.update((current) => {
      const next = new Set(current);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }

  // Tree Node Selection Handlers
  filterByDatabase(databaseName: string): void {
    this.selectedDatabase = databaseName;
    this.selectedSchema = '';
    this.executeSearch();
  }

  filterBySchema(schemaName: string): void {
    this.selectedSchema = schemaName;
    this.executeSearch();
  }

  filterByCategory(categoryIdentifier: string): void {
    this.selectedCategory = categoryIdentifier;
    this.executeSearch();
  }

  filterByTable(tableName: string): void {
    this.searchQuery = tableName;
    this.executeSearch();
  }

  // Selection Checkbox Handlers
  toggleTableSelection(id: string): void {
    this.selectedTableIds.update((current) => {
      const next = new Set(current);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }

  toggleSelectAll(): void {
    const hits = this.store.searchHits();
    const current = this.selectedTableIds();
    if (current.size === hits.length && hits.length > 0) {
      this.selectedTableIds.set(new Set());
    } else {
      this.selectedTableIds.set(new Set(hits.map((h) => h.id)));
    }
  }

  isTableSelected(id: string): boolean {
    return this.selectedTableIds().has(id);
  }

  // Table Detail Inspector Drawer
  async inspectTable(tableId: string): Promise<void> {
    this.isEditingOwner.set(false);
    this.selectedTable.set(null);
    this.selectedTableId.set(tableId);
    this.isInspectorLoading.set(true);
    this.tableSpecificIndexes.set(null);
    try {
      const [detail, history, objRes] = await Promise.all([
        this.store.getTableDetails(tableId),
        this.store.getTableHistory(tableId),
        this.store.getCatalogObjects({ table_id: tableId }).catch(() => null),
      ]);
      this.selectedTable.set(detail);
      this.tableHistory.set(history);
      if (objRes && Array.isArray(objRes.indexes)) {
        this.tableSpecificIndexes.set(objRes.indexes);
      }
    } catch {
      this.showToast('عدم دسترسی یا خطا در بارگذاری شناسنامه جدول', 'error');
      this.selectedTable.set(null);
    } finally {
      this.isInspectorLoading.set(false);
    }
  }

  closeInspector(): void {
    this.isEditingOwner.set(false);
    this.selectedTable.set(null);
    this.selectedTableId.set(null);
    this.tableSpecificIndexes.set(null);
  }

  // AI Suggestion Generation & Approvals
  getColumnAiSuggestions(col: ColumnItem): string[] {
    const multi = col.ai_suggested_descriptions
      ?.map((item) => (item || '').trim())
      .filter((item) => item.length > 0);
    if (multi && multi.length > 0) {
      return multi.slice(0, 3);
    }
    const single = (col.ai_suggested_description || '').trim();
    return single ? [single] : [];
  }

  isColumnSuggestionSelected(col: ColumnItem, suggestion: string): boolean {
    return (
      col.description_source === 'AI_APPROVED' &&
      (col.approved_description || '').trim() === suggestion.trim()
    );
  }

  isSavingColumn(columnId: string): boolean {
    return this.savingColumnIds().has(columnId);
  }

  getColumnSaveError(columnId: string): string | null {
    return this.columnSaveErrors()[columnId] ?? null;
  }

  isColumnSavedRecently(columnId: string): boolean {
    return this.columnSaveSuccessIds().has(columnId);
  }

  private setColumnSaving(columnId: string, saving: boolean): void {
    this.savingColumnIds.update((prev) => {
      const next = new Set(prev);
      if (saving) {
        next.add(columnId);
      } else {
        next.delete(columnId);
      }
      return next;
    });
  }

  private setColumnError(columnId: string, message: string | null): void {
    this.columnSaveErrors.update((prev) => {
      const next = { ...prev };
      if (message) {
        next[columnId] = message;
      } else {
        delete next[columnId];
      }
      return next;
    });
  }

  private markColumnSaved(columnId: string): void {
    this.columnSaveSuccessIds.update((prev) => {
      const next = new Set(prev);
      next.add(columnId);
      return next;
    });
    setTimeout(() => {
      this.columnSaveSuccessIds.update((prev) => {
        const next = new Set(prev);
        next.delete(columnId);
        return next;
      });
    }, 3000);
  }

  readonly useKnowledgeDocs = signal<boolean>(true);

  async generateAiDescriptions(tableId: string): Promise<void> {
    if (this.isGeneratingAi()) return;
    this.isGeneratingAi.set(true);
    this.aiGenerationError.set(null);
    try {
      const updated = await this.store.generateAiDescriptions(tableId, 1500, this.useKnowledgeDocs());
      this.selectedTable.set(updated);
      this.showToast(
        'پیشنهادهای هوش مصنوعی با موفقیت تولید شد. برای اعمال نهایی، پیشنهادها را بررسی و تایید کنید.',
        'success'
      );
    } catch (err: any) {
      const detail =
        typeof err?.error?.detail === 'string'
          ? err.error.detail
          : typeof err?.message === 'string'
            ? err.message
            : '';
      const msg =
        detail || 'خطا در ارتباط با سرویس هوش مصنوعی (Ollama). لطفاً از اجرای سرویس Ollama اطمینان حاصل کنید.';
      this.aiGenerationError.set(msg);
      this.showToast(msg, 'error');
    } finally {
      this.isGeneratingAi.set(false);
    }
  }

  async approveAiTableDescription(tableId: string): Promise<void> {
    try {
      const updated = await this.store.approveAiTableDescription(tableId);
      this.selectedTable.set(updated);
      const history = await this.store.getTableHistory(tableId);
      this.tableHistory.set(history);
      this.showToast('پیشنهاد هوش مصنوعی با موفقیت تایید و به عنوان شرح نهایی ثبت شد', 'success');
    } catch {
      this.showToast('خطا در تایید پیشنهاد هوش مصنوعی', 'error');
    }
  }

  async approveAiColumnDescription(col: ColumnItem, selectedSuggestion?: string): Promise<void> {
    if (this.isSavingColumn(col.id)) return;
    this.setColumnSaving(col.id, true);
    this.setColumnError(col.id, null);
    try {
      const updated = await this.store.approveAiColumnDescription(col.id, selectedSuggestion);
      this.selectedTable.update((curr) => {
        if (!curr) return null;
        return {
          ...curr,
          columns: curr.columns.map((c) => (c.id === col.id ? updated : c)),
        };
      });
      this.markColumnSaved(col.id);
      const history = await this.store.getTableHistory(col.table_id);
      this.tableHistory.set(history);
      this.showToast(`پیشنهاد هوش مصنوعی برای ستون «${col.name}» تایید گردید`, 'success');
    } catch (err: any) {
      const detail =
        typeof err?.error?.detail === 'string'
          ? err.error.detail
          : typeof err?.message === 'string'
            ? err.message
            : '';
      const msg = detail || 'خطا در تایید پیشنهاد هوش مصنوعی ستون';
      this.setColumnError(col.id, msg);
      this.showToast(msg, 'error');
    } finally {
      this.setColumnSaving(col.id, false);
    }
  }

  // Table Approved Description Editor
  async onSaveTableDescription(newDesc: string): Promise<void> {
    const tbl = this.selectedTable();
    if (!tbl) return;
    try {
      await this.store.updateDescription(tbl.id, newDesc);
      this.selectedTable.update((curr) => (curr ? { ...curr, approved_description: newDesc, effective_description: newDesc } : curr));
      const history = await this.store.getTableHistory(tbl.id);
      this.tableHistory.set(history);
      this.showToast('توضیحات جدول با موفقیت ذخیره و در زنجیره تغییرات ثبت شد', 'success');
    } catch {
      this.showToast('خطا در ذخیره توضیحات جدول', 'error');
    }
  }

  // Table Owner Inline Editor
  startEditingOwner(): void {
    const current = this.selectedTable()?.owner || '';
    this.editOwnerValue.set(current);
    this.isEditingOwner.set(true);
  }

  cancelEditingOwner(): void {
    this.isEditingOwner.set(false);
  }

  async saveTableOwner(): Promise<void> {
    const tbl = this.selectedTable();
    if (!tbl) return;
    const newOwner = this.editOwnerValue().trim();
    try {
      const updated = await this.store.updateTableOwner(tbl.id, newOwner);
      this.selectedTable.update((curr) => (curr ? { ...curr, owner: updated.owner } : curr));
      this.isEditingOwner.set(false);
      const history = await this.store.getTableHistory(tbl.id);
      this.tableHistory.set(history);
      this.showToast('مالک جدول با موفقیت ذخیره و در زنجیره تغییرات ثبت شد', 'success');
    } catch {
      this.showToast('خطا در ذخیره مالک جدول', 'error');
    }
  }

  // Column Approved Description Editor
  async onSaveColumnDescription(col: ColumnItem, newDesc: string): Promise<void> {
    if (this.isSavingColumn(col.id)) return;
    this.setColumnSaving(col.id, true);
    this.setColumnError(col.id, null);
    try {
      const updated = await this.store.updateColumnDescription(col.id, newDesc);
      this.selectedTable.update((curr) => {
        if (!curr) return null;
        return {
          ...curr,
          columns: curr.columns.map((c) => (c.id === col.id ? updated : c)),
        };
      });
      this.markColumnSaved(col.id);
      const history = await this.store.getTableHistory(col.table_id);
      this.tableHistory.set(history);
      this.showToast(`توضیحات فیلد ${col.name} ذخیره شد`, 'success');
    } catch (err: any) {
      const detail =
        typeof err?.error?.detail === 'string'
          ? err.error.detail
          : typeof err?.message === 'string'
            ? err.message
            : '';
      const msg = detail || 'خطا در ذخیره توضیحات ستون';
      this.setColumnError(col.id, msg);
      this.showToast(msg, 'error');
    } finally {
      this.setColumnSaving(col.id, false);
    }
  }

  isTextColumn(col: ColumnItem): boolean {
    if (!col || !col.data_type) return false;
    const dt = col.data_type.toLowerCase();
    return (
      dt.includes('char') ||
      dt.includes('text') ||
      dt.includes('string') ||
      dt.includes('clob') ||
      dt.includes('varchar')
    );
  }

  // Column Classification Dropdown Update
  async onClassificationChange(col: ColumnItem, newLevel: string): Promise<void> {
    try {
      const updated = await this.store.updateColumnClassification(col.id, newLevel);
      this.selectedTable.update((curr) => {
        if (!curr) return null;
        return {
          ...curr,
          columns: curr.columns.map((c) => (c.id === col.id ? updated : c)),
        };
      });
      const history = await this.store.getTableHistory(col.table_id);
      this.tableHistory.set(history);
      this.showToast(`سطح محرمانگی فیلد ${col.name} به ${newLevel} تغییر یافت`, 'success');
    } catch {
      this.showToast('خطا در تغییر سطح محرمانگی', 'error');
    }
  }

  // Toast Helper
  showToast(message: string, type: 'success' | 'error' | 'info' = 'success'): void {
    this.toastMessage.set(message);
    this.toastType.set(type);
    setTimeout(() => {
      this.toastMessage.set(null);
    }, 4000);
  }

  trackByHitId(index: number, hit: SearchHit): string {
    return hit.id;
  }

  onTableScroll(scrolledIndex: number): void {
    const total = this.store.searchHits().length;
    if (total > 0 && scrolledIndex + 15 >= total) {
      if (this.store.hasMore() && !this.store.isLoading()) {
        void this.store.loadNextPage();
      }
    }
  }
}
