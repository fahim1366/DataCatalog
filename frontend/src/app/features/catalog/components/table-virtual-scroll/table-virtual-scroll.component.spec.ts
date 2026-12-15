import { describe, it, expect, vi, beforeEach } from 'vitest';
import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { TableVirtualScrollComponent } from './table-virtual-scroll.component';
import { CatalogStore } from '../../stores/catalog.store';

describe('TableVirtualScrollComponent (T029)', () => {
  let isLoadingSig = signal(false);
  let searchHitsSig = signal<any[]>([]);

  beforeEach(async () => {
    isLoadingSig = signal(false);
    searchHitsSig = signal([]);

    await TestBed.configureTestingModule({
      imports: [TableVirtualScrollComponent],
      providers: [
        provideRouter([]),
        {
          provide: CatalogStore,
          useValue: {
            isLoading: isLoadingSig,
            searchHits: searchHitsSig,
            hasMore: signal(false),
            loadNextPage: vi.fn(),
          },
        },
      ],
    }).compileComponents();
  });

  it('should render Persian RTL strings and zero English UI strings in empty/loading states', () => {
    const fixture = TestBed.createComponent(TableVirtualScrollComponent);
    fixture.detectChanges();
    const emptyText = fixture.nativeElement.textContent || '';
    expect(emptyText).not.toContain('No catalog items found');
    expect(emptyText).toContain('موردی یافت نشد');

    isLoadingSig.set(true);
    fixture.detectChanges();
    const loadingText = fixture.nativeElement.textContent || '';
    expect(loadingText).not.toContain('Loading catalog items');
    expect(loadingText).toContain('در حال بارگذاری');
  });

  it('should render Persian column headers when items are present', () => {
    searchHitsSig.set([
      {
        id: 't1',
        name: 'customers',
        database_name: 'core_db',
        schema_name: 'public',
        effective_description: '',
        status: 'ACTIVE',
      },
    ]);
    const fixture = TestBed.createComponent(TableVirtualScrollComponent);
    fixture.detectChanges();
    const domText = fixture.nativeElement.textContent || '';
    expect(domText).not.toContain('Table Name');
    expect(domText).not.toContain('Database / Schema');
    expect(domText).not.toContain('Description');
    expect(domText).not.toContain('Status');
    expect(domText).toContain('نام جدول');
    expect(domText).toContain('پایگاه داده / اسکیما');
    expect(domText).toContain('توضیحات');
    expect(domText).toContain('وضعیت');
  });
});
