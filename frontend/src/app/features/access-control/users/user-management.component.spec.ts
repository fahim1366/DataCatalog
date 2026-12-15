import { describe, it, expect, vi, beforeEach } from 'vitest';
import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { provideRouter } from '@angular/router';

import { UserManagementComponent } from './user-management.component';
import { UserManagementService } from '../services/user-management.service';
import { RoleManagementService } from '../services/role-management.service';
import { RbacService } from '../../../core/auth/rbac.service';

describe('UserManagementComponent (T027)', () => {
  let mockUserService: any;
  let mockRoleService: any;
  let mockRbacService: any;

  beforeEach(async () => {
    mockUserService = {
      getUsers: vi.fn().mockReturnValue(of({ items: [], total: 25, page: 1, page_size: 5 })),
      getCategoryTree: vi.fn().mockReturnValue(of([])),
      getAllConnections: vi.fn().mockReturnValue(of([])),
      getPhysicalTree: vi.fn().mockReturnValue(of([])),
      getUserAssignedDatabases: vi.fn().mockReturnValue(of([])),
      getUserDirectPermissions: vi.fn().mockReturnValue(of([])),
      createUser: vi.fn().mockReturnValue(of({ id: 'u1', username: 'u1', full_name: 'Ali Rezaei' })),
      updateUser: vi.fn().mockReturnValue(of({ id: 'u1', username: 'u1', full_name: 'Ali Rezaei' })),
      updateUserAssignedDatabases: vi.fn().mockReturnValue(of({})),
      bulkUpdateUserPermissions: vi.fn().mockReturnValue(of({})),
      resetPassword: vi.fn().mockReturnValue(of({})),
      updateUserStatus: vi.fn().mockReturnValue(of({})),
      deleteUser: vi.fn().mockReturnValue(of({})),
    };
    mockRoleService = {
      getAllRolesList: vi.fn().mockReturnValue(of([])),
    };
    mockRbacService = {
      hasPermission: vi.fn().mockReturnValue(true),
      isSuperadmin: vi.fn().mockReturnValue(true),
    };

    await TestBed.configureTestingModule({
      imports: [UserManagementComponent],
      providers: [
        provideRouter([]),
        { provide: UserManagementService, useValue: mockUserService },
        { provide: RoleManagementService, useValue: mockRoleService },
        { provide: RbacService, useValue: mockRbacService },
      ],
    }).compileComponents();
  });

  it('should pass server-side page, page_size, and search params instead of page_size: 1000', () => {
    const fixture = TestBed.createComponent(UserManagementComponent);
    const comp = fixture.componentInstance;
    fixture.detectChanges();

    expect(mockUserService.getUsers).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, page_size: 5 }),
    );
    expect(mockUserService.getUsers).not.toHaveBeenCalledWith(
      expect.objectContaining({ page_size: 1000 }),
    );

    mockUserService.getUsers.mockClear();
    comp.goToPage(2);
    expect(mockUserService.getUsers).toHaveBeenCalledWith(
      expect.objectContaining({ page: 2, page_size: 5 }),
    );
  });

  it('should save created user with flattened RxJS pipeline', () => {
    const fixture = TestBed.createComponent(UserManagementComponent);
    const comp = fixture.componentInstance;
    fixture.detectChanges();

    comp.isCreateMode.set(true);
    comp.formFirstName.set('Ali');
    comp.formLastName.set('Rezaei');
    comp.formUsername.set('ali_r');
    comp.formEmail.set('ali@example.com');
    comp.formPassword.set('StrongPass123!');
    comp.saveUser();

    expect(mockUserService.createUser).toHaveBeenCalled();
    expect(mockUserService.updateUserAssignedDatabases).toHaveBeenCalled();
    expect(mockUserService.bulkUpdateUserPermissions).toHaveBeenCalled();
  });
});
