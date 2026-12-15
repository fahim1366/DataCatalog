import { describe, it, expect, vi, beforeEach } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { provideRouter } from '@angular/router';

import { LoginComponent } from './login.component';
import { AuthService } from '../../core/auth/auth.service';

describe('LoginComponent', () => {
  let mockAuthService: any;

  beforeEach(async () => {
    mockAuthService = {
      login: vi.fn().mockReturnValue(of({})),
    };

    await TestBed.configureTestingModule({
      imports: [LoginComponent],
      providers: [
        provideRouter([]),
        { provide: AuthService, useValue: mockAuthService },
      ],
    }).compileComponents();
  });

  it('should not render demo access section or demo credentials', () => {
    const fixture = TestBed.createComponent(LoginComponent);
    fixture.detectChanges();

    const domText = fixture.nativeElement.textContent || '';
    expect(domText).not.toContain('Demo Access');
    expect(domText).not.toContain('Admin#2026');
    expect(domText).not.toContain('Steward#2026');
    expect(domText).not.toContain('Analyst#2026');
    expect(fixture.nativeElement.querySelector('.demo-buttons-grid')).toBeNull();
  });
});
