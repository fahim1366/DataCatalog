import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable, from } from 'rxjs';
import {
  CompletenessReport,
  ClassificationReport,
  ReportRefreshResponse,
  ReportPreviewItem,
} from '../models/report.models';

@Injectable({
  providedIn: 'root',
})
export class ReportService {
  private readonly http = inject(HttpClient);
  private readonly baseUrl = '/api/v1/reports';

  /**
   * Retrieves aggregated metadata completeness metrics across all or selected databases.
   */
  getCompletenessReport(connectionIds?: string[], excludeLowRowTables: boolean = false): Observable<CompletenessReport> {
    let params = new HttpParams();
    if (connectionIds && connectionIds.length > 0) {
      connectionIds.forEach((id) => {
        params = params.append('connection_ids', id);
      });
    }
    if (excludeLowRowTables) {
      params = params.set('exclude_low_row_tables', 'true');
    }
    return this.http.get<CompletenessReport>(`${this.baseUrl}/completeness`, { params });
  }

  /**
   * Retrieves security classification and PII distribution metrics across all or selected databases.
   */
  getClassificationDistribution(connectionIds?: string[], excludeLowRowTables: boolean = false): Observable<ClassificationReport> {
    let params = new HttpParams();
    if (connectionIds && connectionIds.length > 0) {
      connectionIds.forEach((id) => {
        params = params.append('connection_ids', id);
      });
    }
    if (excludeLowRowTables) {
      params = params.set('exclude_low_row_tables', 'true');
    }
    return this.http.get<ClassificationReport>(`${this.baseUrl}/classification-distribution`, { params });
  }

  /**
   * Triggers non-blocking concurrent refresh of all reporting materialized views.
   */
  refreshMaterializedViews(): Observable<ReportRefreshResponse> {
    return this.http.post<ReportRefreshResponse>(`${this.baseUrl}/refresh`, {});
  }

  /**
   * Fetches data dictionary preview items including both source and approved descriptions.
   */
  getReportPreview(connectionIds?: string[], limit: number = 100, excludeLowRowTables: boolean = false): Observable<ReportPreviewItem[]> {
    let params = new HttpParams().set('limit', limit);
    if (connectionIds && connectionIds.length > 0) {
      connectionIds.forEach((id) => {
        params = params.append('connection_ids', id);
      });
    }
    if (excludeLowRowTables) {
      params = params.set('exclude_low_row_tables', 'true');
    }
    return this.http.get<ReportPreviewItem[]>(`${this.baseUrl}/preview`, { params });
  }

  /**
   * Exports executive reporting summary to JSON, CSV, or XLSX format
   * via the async 202 export job + status polling + artifact download flow.
   */
  exportReports(format: 'json' | 'csv' | 'xlsx', connectionIds?: string[], excludeLowRowTables: boolean = false): Observable<Blob> {
    return from(this.executeAsyncExport(format, connectionIds, excludeLowRowTables));
  }

  private async executeAsyncExport(
    format: 'json' | 'csv' | 'xlsx',
    connectionIds?: string[],
    excludeLowRowTables: boolean = false
  ): Promise<Blob> {
    let params = new HttpParams().set('format', format);
    if (connectionIds && connectionIds.length > 0) {
      connectionIds.forEach((id) => {
        params = params.append('connection_ids', id);
      });
    }
    if (excludeLowRowTables) {
      params = params.set('exclude_low_row_tables', 'true');
    }

    const { firstValueFrom } = await import('rxjs');
    const accepted = await firstValueFrom(
      this.http.get<{
        job_id: string;
        status: string;
        status_url: string;
        download_url: string;
      }>(`${this.baseUrl}/export`, { params })
    );

    const statusUrl = accepted.status_url || `${this.baseUrl}/export/${accepted.job_id}/status`;
    const downloadUrl = accepted.download_url || `${this.baseUrl}/export/${accepted.job_id}/download`;

    for (let attempt = 0; attempt < 60; attempt++) {
      const statusRes = await firstValueFrom(
        this.http.get<{ status: string; error_message?: string | null }>(statusUrl)
      );
      if (statusRes.status === 'COMPLETED') {
        return firstValueFrom(this.http.get(downloadUrl, { responseType: 'blob' }));
      }
      if (statusRes.status === 'FAILED' || statusRes.status === 'EXPIRED') {
        throw new Error(statusRes.error_message || 'خطا در تولید فایل خروجی گزارش');
      }
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }

    throw new Error('زمان انتظار برای آماده‌سازی خروجی گزارش به پایان رسید.');
  }
}

