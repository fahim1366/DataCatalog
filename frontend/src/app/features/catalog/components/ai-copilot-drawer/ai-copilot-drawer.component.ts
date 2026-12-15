import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  model,
  output,
  signal,
  untracked,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import {
  AiAskSource,
  AiCopilotService,
  AiHealthResponse,
  AiIndexResponse,
  DocumentAiSource,
  TableAiSource,
} from '../../services/ai-copilot.service';
import { RbacService } from '../../../../core/auth/rbac.service';

export interface CopilotMessage {
  id: string;
  role: 'user' | 'assistant' | 'error';
  content: string;
  sources?: AiAskSource[];
  model?: string;
  timestamp: Date;
}

@Component({
  selector: 'app-ai-copilot-drawer',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink],
  templateUrl: './ai-copilot-drawer.component.html',
  styleUrls: ['./ai-copilot-drawer.component.css'],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class AiCopilotDrawerComponent {
  private readonly aiService = inject(AiCopilotService);
  private readonly rbac = inject(RbacService);

  readonly visible = model<boolean>(false);
  readonly defaultDatabase = input<string>('');
  readonly selectTable = output<string>();

  readonly health = signal<AiHealthResponse | null>(null);
  readonly isCheckingHealth = signal<boolean>(false);
  readonly isIndexing = signal<boolean>(false);
  readonly indexSummary = signal<AiIndexResponse | null>(null);
  readonly indexError = signal<string | null>(null);

  readonly messages = signal<CopilotMessage[]>([]);
  readonly questionInput = signal<string>('');
  readonly isAsking = signal<boolean>(false);
  readonly scopeToDefaultDatabase = signal<boolean>(true);

  readonly starterPrompts: readonly string[] = [
    'کدام جداول حاوی اطلاعات محرمانه یا هویتی (PII) هستند؟',
    'جداول دارای بیشترین تعداد رکورد و ارتباطات کلید خارجی را معرفی کن.',
    'کدام جداول هنوز توضیحات مصوب ندارند؟',
  ];

  readonly canIndexMetadata = computed<boolean>(() => {
    if (typeof this.rbac.hasAnyPermission === 'function') {
      return this.rbac.hasAnyPermission(['MANAGE_CONNECTIONS', 'EDIT_DESCRIPTION']);
    }
    return this.rbac.hasPermission('EDIT_DESCRIPTION');
  });

  readonly activeDatabaseScope = computed<string | undefined>(() => {
    const db = this.defaultDatabase().trim();
    if (!db || !this.scopeToDefaultDatabase()) {
      return undefined;
    }
    return db;
  });

  constructor() {
    effect(() => {
      const isOpen = this.visible();
      if (isOpen) {
        untracked(() => {
          this.checkHealth();
          if (this.defaultDatabase().trim()) {
            this.scopeToDefaultDatabase.set(true);
          }
        });
      }
    });
  }

  close(): void {
    this.visible.set(false);
  }

  checkHealth(): void {
    this.isCheckingHealth.set(true);
    this.aiService.getHealth().subscribe({
      next: (res) => {
        this.health.set(res);
        this.isCheckingHealth.set(false);
      },
      error: () => {
        this.health.set({
          available: false,
          models: [],
          base_url: '',
          configured_model: '',
        });
        this.isCheckingHealth.set(false);
      },
    });
  }

  triggerIndex(): void {
    if (this.isIndexing()) {
      return;
    }
    this.isIndexing.set(true);
    this.indexError.set(null);
    this.indexSummary.set(null);

    this.aiService.indexMetadata().subscribe({
      next: (res) => {
        this.indexSummary.set(res);
        this.isIndexing.set(false);
      },
      error: (err) => {
        const detail = err?.error?.detail || 'خطا در به‌روزرسانی ایندکس هوشمند متادیتا';
        this.indexError.set(detail);
        this.isIndexing.set(false);
      },
    });
  }

  useStarterPrompt(prompt: string): void {
    this.questionInput.set(prompt);
    this.sendQuestion();
  }

  toggleDatabaseScope(): void {
    this.scopeToDefaultDatabase.update((v) => !v);
  }

  onInputKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      this.sendQuestion();
    }
  }

  sendQuestion(): void {
    const q = this.questionInput().trim();
    if (!q || this.isAsking()) {
      return;
    }

    const userMsg: CopilotMessage = {
      id: `user-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      role: 'user',
      content: q,
      timestamp: new Date(),
    };

    this.messages.update((prev) => [...prev, userMsg]);
    this.questionInput.set('');
    this.isAsking.set(true);

    const dbScope = this.activeDatabaseScope();
    this.aiService.ask(q, dbScope).subscribe({
      next: (res) => {
        const assistantMsg: CopilotMessage = {
          id: `ai-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          role: 'assistant',
          content: res.answer,
          sources: res.sources || [],
          model: res.model,
          timestamp: new Date(),
        };
        this.messages.update((prev) => [...prev, assistantMsg]);
        this.isAsking.set(false);
      },
      error: (err) => {
        const detail =
          err?.error?.detail || 'خطا در دریافت پاسخ از دستیار هوشمند. لطفاً وضعیت Ollama را بررسی کنید.';
        const errMsg: CopilotMessage = {
          id: `err-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          role: 'error',
          content: detail,
          timestamp: new Date(),
        };
        this.messages.update((prev) => [...prev, errMsg]);
        this.isAsking.set(false);
      },
    });
  }

  isDocumentSource(source: AiAskSource): source is DocumentAiSource {
    return source.source_type === 'DOCUMENT';
  }

  isTableSource(source: AiAskSource): source is TableAiSource {
    return source.source_type !== 'DOCUMENT';
  }

  onSourceClick(source: AiAskSource): void {
    if (this.isTableSource(source)) {
      this.selectTable.emit(source.table_id);
      this.visible.set(false);
    }
  }

  formatRelevancePercent(score: number): number {
    if (!Number.isFinite(score)) {
      return 0;
    }
    const pct = score <= 1 ? score * 100 : score;
    return Math.max(0, Math.min(100, Math.round(pct)));
  }

  clearConversation(): void {
    this.messages.set([]);
  }
}
