import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { provideRouter } from '@angular/router';
import { By } from '@angular/platform-browser';
import { signal } from '@angular/core';
import { AiCopilotDrawerComponent } from './ai-copilot-drawer.component';
import { AiAskResponse, AiHealthResponse, AiIndexResponse } from '../../services/ai-copilot.service';
import { RbacService } from '../../../../core/auth/rbac.service';

describe('AiCopilotDrawerComponent', () => {
  let fixture: ComponentFixture<AiCopilotDrawerComponent>;
  let component: AiCopilotDrawerComponent;
  let httpMock: HttpTestingController;
  let canEditOrManage = signal(true);

  beforeEach(async () => {
    canEditOrManage = signal(true);

    await TestBed.configureTestingModule({
      imports: [AiCopilotDrawerComponent],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        {
          provide: RbacService,
          useValue: {
            hasAnyPermission: () => canEditOrManage(),
            hasPermission: () => canEditOrManage(),
          },
        },
      ],
    }).compileComponents();

    httpMock = TestBed.inject(HttpTestingController);
    fixture = TestBed.createComponent(AiCopilotDrawerComponent);
    component = fixture.componentInstance;
  });

  afterEach(() => {
    httpMock.verify();
  });

  function openDrawer(defaultDb = ''): void {
    if (defaultDb) {
      fixture.componentRef.setInput('defaultDatabase', defaultDb);
    }
    fixture.componentRef.setInput('visible', true);
    fixture.detectChanges();
  }

  it('should display online Ollama status pill when health check succeeds', () => {
    openDrawer();

    const healthReq = httpMock.expectOne('/api/v1/ai/health');
    expect(healthReq.request.method).toBe('GET');
    const mockHealth: AiHealthResponse = {
      available: true,
      models: ['llama3.2:latest'],
      base_url: 'http://localhost:11434',
      configured_model: 'llama3.2:latest',
    };
    healthReq.flush(mockHealth);
    fixture.detectChanges();

    const pill = fixture.debugElement.query(By.css('.status-online'));
    expect(pill).toBeTruthy();
    expect(pill.nativeElement.textContent).toContain('آنلاین • llama3.2:latest');
  });

  it('should display offline Ollama status pill when Ollama is unavailable', () => {
    openDrawer();

    const healthReq = httpMock.expectOne('/api/v1/ai/health');
    healthReq.flush({
      available: false,
      models: [],
      base_url: 'http://localhost:11434',
      configured_model: 'llama3.2:latest',
    });
    fixture.detectChanges();

    const pill = fixture.debugElement.query(By.css('.status-offline'));
    expect(pill).toBeTruthy();
    expect(pill.nativeElement.textContent).toContain('آفلاین (Ollama در دسترس نیست)');
  });

  it('should trigger metadata indexing and show Persian summary badge', () => {
    openDrawer();
    httpMock.expectOne('/api/v1/ai/health').flush({
      available: true,
      models: ['llama3.2:latest'],
      base_url: 'http://localhost:11434',
      configured_model: 'llama3.2:latest',
    });
    fixture.detectChanges();

    const indexBtn = fixture.debugElement.query(By.css('.btn-index-metadata'));
    expect(indexBtn).toBeTruthy();
    indexBtn.nativeElement.click();

    const indexReq = httpMock.expectOne('/api/v1/ai/index');
    expect(indexReq.request.method).toBe('POST');
    const mockIndex: AiIndexResponse = { indexed: 3, skipped: 5, total: 8 };
    indexReq.flush(mockIndex);
    fixture.detectChanges();

    const summary = fixture.debugElement.query(By.css('.index-summary-badge'));
    expect(summary).toBeTruthy();
    expect(summary.nativeElement.textContent).toContain('3 جدول ایندکس شد، 5 جدول بدون تغییر');
  });

  it('should hide index button when user lacks EDIT_DESCRIPTION and MANAGE_CONNECTIONS', () => {
    canEditOrManage.set(false);
    openDrawer();
    httpMock.expectOne('/api/v1/ai/health').flush({
      available: true,
      models: [],
      base_url: 'http://localhost:11434',
      configured_model: 'llama3.2:latest',
    });
    fixture.detectChanges();

    const indexBtn = fixture.debugElement.query(By.css('.btn-index-metadata'));
    expect(indexBtn).toBeNull();
  });

  it('should send question to POST /api/v1/ai/ask, render Persian answer with sources, and emit selectTable on click', () => {
    openDrawer('prod_db');
    httpMock.expectOne('/api/v1/ai/health').flush({
      available: true,
      models: ['llama3.2:latest'],
      base_url: 'http://localhost:11434',
      configured_model: 'llama3.2:latest',
    });
    fixture.detectChanges();

    const starterChips = fixture.debugElement.queryAll(By.css('.starter-prompt-chip'));
    expect(starterChips.length).toBe(3);

    starterChips[0].nativeElement.click();
    fixture.detectChanges();

    const askReq = httpMock.expectOne('/api/v1/ai/ask');
    expect(askReq.request.method).toBe('POST');
    expect(askReq.request.body).toEqual({
      question: 'کدام جداول حاوی اطلاعات محرمانه یا هویتی (PII) هستند؟',
      database: 'prod_db',
      top_k: 6,
    });

    const mockAsk: AiAskResponse = {
      answer: 'جدول مشتریان شامل ستون‌های کد ملی و شماره همراه با سطح محرمانگی PII است.',
      model: 'llama3.2:latest',
      sources: [
        {
          table_id: 'tbl-uuid-101',
          database_name: 'prod_db',
          schema_name: 'core',
          table_name: 'customers',
          relevance_score: 0.92,
        },
      ],
    };
    askReq.flush(mockAsk);
    fixture.detectChanges();

    const content = fixture.nativeElement.textContent;
    expect(content).toContain('جدول مشتریان شامل ستون‌های کد ملی و شماره همراه با سطح محرمانگی PII است.');

    const sourceChip = fixture.debugElement.query(By.css('.source-chip'));
    expect(sourceChip).toBeTruthy();
    expect(sourceChip.nativeElement.textContent).toContain('prod_db.core.customers');
    expect(sourceChip.nativeElement.textContent).toContain('92%');

    const emitSpy = vi.spyOn(component.selectTable, 'emit');
    sourceChip.nativeElement.click();
    fixture.detectChanges();

    expect(emitSpy).toHaveBeenCalledWith('tbl-uuid-101');
    expect(component.visible()).toBe(false);
  });
});
