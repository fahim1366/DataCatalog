import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { provideRouter } from '@angular/router';

import { LoginComponent } from './login.component';
import { AuthService } from '../../core/auth/auth.service';
import { environment } from '../../../environments/environment';

describe('LoginComponent Production Gate (T030)', () => {
  let mockAuthService: any;
  let originalProd: boolean;

  beforeEach(async () => {
    originalProd = environment.production;
    environment.production = true;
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

  afterEach(() => {
    environment.production = originalProd;
  });

  it('should hide demo credentials and disable loginWithDemo when environment.production is true', () => {
    const fixture = TestBed.createComponent(LoginComponent);
    const comp = fixture.componentInstance;
    fixture.detectChanges();

    const domText = fixture.nativeElement.textContent || '';
    expect(domText).not.toContain('Admin#2026');
    expect(domText).not.toContain('Steward#2026');
    expect(domText).not.toContain('Analyst#2026');
    expect(fixture.nativeElement.querySelector('.demo-buttons-grid')).toBeNull();

    comp.loginWithDemo('admin', 'Admin#2026');
    expect(mockAuthService.login).not.toHaveBeenCalled();
  });
});
