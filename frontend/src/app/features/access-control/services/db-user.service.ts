import { Injectable, inject } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable } from 'rxjs';
import {
  ConnectionAssignmentResponse,
  DbUserDescriptionResponse,
  DbUserMonitorResponse,
  UpdateConnectionAssignmentRequest,
  UpdateDbUserDescriptionRequest,
} from '../models/db-user.models';

@Injectable({
  providedIn: 'root',
})
export class DbUserService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = '/api/v1/connections';

  /**
   * Retrieves active database users, roles, governance metadata, and annotations for a connection.
   */
  getDatabaseUsers(connectionId: string): Observable<DbUserMonitorResponse> {
    return this.http.get<DbUserMonitorResponse>(`${this.baseUrl}/${connectionId}/db-users`);
  }

  /**
   * Assigns, updates, or clears the responsible expert and assignment date for a connection.
   */
  updateConnectionAssignment(
    connectionId: string,
    payload: UpdateConnectionAssignmentRequest
  ): Observable<ConnectionAssignmentResponse> {
    return this.http.patch<ConnectionAssignmentResponse>(
      `${this.baseUrl}/${connectionId}/assignment`,
      payload
    );
  }

  /**
   * Upserts the governance description for a specific database user on a connection.
   */
  updateDbUserDescription(
    connectionId: string,
    dbUsername: string,
    description: string | null
  ): Observable<DbUserDescriptionResponse> {
    const payload: UpdateDbUserDescriptionRequest = { description };
    return this.http.patch<DbUserDescriptionResponse>(
      `${this.baseUrl}/${connectionId}/db-users/${encodeURIComponent(dbUsername)}/description`,
      payload
    );
  }
}
