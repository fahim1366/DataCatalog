import { describe, it, expect, vi, beforeEach } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { provideRouter } from '@angular/router';

import { RoleManagementComponent } from './role-management.component';
import { RoleManagementService } from '../services/role-management.service';
import { RbacService } from '../../../core/auth/rbac.service';

describe('RoleManagementComponent (T028)', () => {
  let mockRoleService: any;
  let mockRbacService: any;

  beforeEach(async () => {
    mockRoleService = {
      getRoles: vi.fn().mockReturnValue(of({ items: [], total: 10, page: 1, page_size: 20 })),
      getAllRolesList: vi.fn().mockReturnValue(of([])),
      getPermissionsRegistry: vi.fn().mockReturnValue(of([])),
      getRolePermissions: vi.fn().mockReturnValue(of([])),
      getRoleUsers: vi.fn().mockReturnValue(of([])),
      createRole: vi.fn().mockReturnValue(of({ id: 'r1', name: 'R1' })),
      updateRole: vi.fn().mockReturnValue(of({ id: 'r1', name: 'R1' })),
      updateRolePermissions: vi.fn().mockReturnValue(of([])),
      deleteRole: vi.fn().mockReturnValue(of({})),
    };
    mockRbacService = {
      hasPermission: vi.fn().mockReturnValue(true),
      isSuperadmin: vi.fn().mockReturnValue(true),
    };

    await TestBed.configureTestingModule({
      imports: [RoleManagementComponent],
      providers: [
        provideRouter([]),
        { provide: RoleManagementService, useValue: mockRoleService },
        { provide: RbacService, useValue: mockRbacService },
      ],
    }).compileComponents();
  });

  it('should call server-side getRoles with page and page_size instead of getAllRolesList', () => {
    const fixture = TestBed.createComponent(RoleManagementComponent);
    fixture.detectChanges();

    expect(mockRoleService.getRoles).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, page_size: 5 }),
    );
    expect(mockRoleService.getAllRolesList).not.toHaveBeenCalled();
  });

  it('should save created role with flattened RxJS pipeline', () => {
    const fixture = TestBed.createComponent(RoleManagementComponent);
    const comp = fixture.componentInstance;
    fixture.detectChanges();

    comp.isCreateMode.set(true);
    comp.formEnglishName.set('CustomRole');
    comp.formPersianName.set('نقش سفارشی');
    comp.saveRole();

    expect(mockRoleService.createRole).toHaveBeenCalled();
    expect(mockRoleService.updateRolePermissions).toHaveBeenCalled();
  });
});
