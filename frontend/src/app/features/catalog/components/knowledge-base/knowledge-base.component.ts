import {
  ChangeDetectionStrategy,
  Component,
  OnDestroy,
  OnInit,
  computed,
  inject,
  signal,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';
import {
  KnowledgeBaseService,
  KnowledgeDocumentItem,
  KnowledgeDocumentStatus,
  KnowledgeScopeType,
} from '../../services/knowledge-base.service';
import { HasPermissionDirective } from '../../../../core/directives/has-permission.directive';

@Component({
  selector: 'app-knowledge-base',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink, HasPermissionDirective],
  templateUrl: './knowledge-base.component.html',
  styleUrls: ['./knowledge-base.component.css'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class KnowledgeBaseComponent implements OnInit, OnDestroy {
  private readonly kbService = inject(KnowledgeBaseService);
  private pollTimer: ReturnType<typeof setInterval> | null = null;

  readonly documents = signal<KnowledgeDocumentItem[]>([]);
  readonly total = signal<number>(0);
  readonly page = signal<number>(1);
  readonly pageSize = signal<number>(20);
  readonly isLoading = signal<boolean>(false);
  readonly errorMessage = signal<string | null>(null);
  readonly successMessage = signal<string | null>(null);

  // Filters
  readonly filterScopeType = signal<KnowledgeScopeType | ''>('');
  readonly filterStatus = signal<KnowledgeDocumentStatus | ''>('');

  // Upload form state
  readonly selectedFile = signal<File | null>(null);
  readonly isDragging = signal<boolean>(false);
  readonly uploadScopeType = signal<KnowledgeScopeType>('GLOBAL');
  readonly uploadScopeId = signal<string>('');
  readonly uploadTitle = signal<string>('');
  readonly isUploading = signal<boolean>(false);

  readonly totalPages = computed<number>(() =>
    Math.max(1, Math.ceil(this.total() / this.pageSize()))
  );

  ngOnInit(): void {
    this.loadDocuments();
  }

  ngOnDestroy(): void {
    this.stopPolling();
  }

  async loadDocuments(): Promise<void> {
    this.isLoading.set(true);
    this.errorMessage.set(null);
    try {
      const resp = await firstValueFrom(
        this.kbService.listDocuments(this.page(), this.pageSize(), {
          scope_type: this.filterScopeType(),
          status: this.filterStatus(),
        })
      );
      this.documents.set(resp.items);
      this.total.set(resp.total);

      const hasPending = resp.items.some(
        (d) => d.status === 'PENDING' || d.status === 'INDEXING'
      );
      if (hasPending) {
        this.startPolling();
      } else {
        this.stopPolling();
      }
    } catch (err: any) {
      const detail = typeof err?.error?.detail === 'string' ? err.error.detail : '';
      this.errorMessage.set(detail || 'خطا در دریافت فهرست اسناد دانش.');
    } finally {
      this.isLoading.set(false);
    }
  }

  private startPolling(): void {
    if (this.pollTimer) return;
    this.pollTimer = setInterval(() => {
      void this.loadDocuments();
    }, 3000);
  }

  private stopPolling(): void {
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
  }

  onDragOver(event: DragEvent): void {
    event.preventDefault();
    this.isDragging.set(true);
  }

  onDragLeave(event: DragEvent): void {
    event.preventDefault();
    this.isDragging.set(false);
  }

  onDrop(event: DragEvent): void {
    event.preventDefault();
    this.isDragging.set(false);
    const file = event.dataTransfer?.files?.[0] ?? null;
    if (file) {
      this.selectFile(file);
    }
  }

  onFileSelected(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0] ?? null;
    if (file) {
      this.selectFile(file);
    }
  }

  private selectFile(file: File): void {
    this.errorMessage.set(null);
    const ext = file.name.split('.').pop()?.toLowerCase() ?? '';
    if (!['pdf', 'docx', 'md', 'txt'].includes(ext)) {
      this.errorMessage.set('فرمت فایل پشتیبانی نمی‌شود. فقط PDF، Word، Markdown و TXT مجاز است.');
      return;
    }
    if (file.size > 20 * 1024 * 1024) {
      this.errorMessage.set('حجم فایل نباید بیشتر از ۲۰ مگابایت باشد.');
      return;
    }
    this.selectedFile.set(file);
  }

  async upload(): Promise<void> {
    const file = this.selectedFile();
    if (!file || this.isUploading()) return;

    if (this.uploadScopeType() !== 'GLOBAL' && !this.uploadScopeId().trim()) {
      this.errorMessage.set('لطفاً شناسه محدوده (UUID) را وارد کنید.');
      return;
    }

    this.isUploading.set(true);
    this.errorMessage.set(null);
    this.successMessage.set(null);
    try {
      await firstValueFrom(
        this.kbService.uploadDocument(
          file,
          this.uploadScopeType(),
          this.uploadScopeId(),
          this.uploadTitle()
        )
      );
      this.selectedFile.set(null);
      this.uploadTitle.set('');
      this.successMessage.set('سند با موفقیت در صف ایندکس قرار گرفت.');
      this.page.set(1);
      await this.loadDocuments();
    } catch (err: any) {
      const detail = typeof err?.error?.detail === 'string' ? err.error.detail : '';
      this.errorMessage.set(detail || 'خطا در بارگذاری سند.');
    } finally {
      this.isUploading.set(false);
    }
  }

  async reindex(doc: KnowledgeDocumentItem): Promise<void> {
    this.errorMessage.set(null);
    this.successMessage.set(null);
    try {
      await firstValueFrom(this.kbService.reindexDocument(doc.id));
      this.successMessage.set(`بازایندکس سند «${doc.title}» آغاز شد.`);
      await this.loadDocuments();
    } catch (err: any) {
      const detail = typeof err?.error?.detail === 'string' ? err.error.detail : '';
      this.errorMessage.set(detail || 'خطا در درخواست بازایندکس.');
    }
  }

  async deleteDoc(doc: KnowledgeDocumentItem): Promise<void> {
    this.errorMessage.set(null);
    this.successMessage.set(null);
    try {
      await firstValueFrom(this.kbService.deleteDocument(doc.id));
      this.successMessage.set(`سند «${doc.title}» حذف شد.`);
      await this.loadDocuments();
    } catch (err: any) {
      const detail = typeof err?.error?.detail === 'string' ? err.error.detail : '';
      this.errorMessage.set(detail || 'خطا در حذف سند.');
    }
  }

  changePage(nextPage: number): void {
    if (nextPage < 1 || nextPage > this.totalPages()) return;
    this.page.set(nextPage);
    void this.loadDocuments();
  }

  statusLabel(status: KnowledgeDocumentStatus): string {
    switch (status) {
      case 'PENDING':
        return 'در صف';
      case 'INDEXING':
        return 'در حال ایندکس';
      case 'READY':
        return 'آماده';
      case 'FAILED':
        return 'خطا';
    }
  }

  scopeLabel(scopeType: KnowledgeScopeType): string {
    switch (scopeType) {
      case 'GLOBAL':
        return 'سراسری (Global)';
      case 'DATABASE':
        return 'پایگاه داده';
      case 'SCHEMA':
        return 'اسکیما';
      case 'CATEGORY':
        return 'دسته‌بندی';
    }
  }

  formatFileSize(bytes: number): string {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }
}
