from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

import httpx

from backend.src.core.config import settings
from backend.src.models.catalog import CatalogColumn, CatalogTable, ClassificationLevel

logger = logging.getLogger(__name__)

MASKED_PII_VALUE = "***MASKED_PII***"
MAX_SAMPLE_STRING_LENGTH = 120

SENSITIVE_COLUMN_PATTERNS: tuple[str, ...] = (
    "national_code",
    "national_id",
    "ssn",
    "password",
    "secret",
    "token",
    "mobile",
    "phone",
    "email",
    "card",
    "pan",
    "iban",
    "sheba",
    "account_no",
)


class OllamaServiceError(Exception):
    """Domain exception for Ollama AI service failures with HTTP status code and Persian detail."""

    def __init__(self, message: str, status_code: int = 503) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _is_sensitive_column(column_name: str, column: Optional[CatalogColumn] = None) -> bool:
    """Returns True if a column is classified as PII/CONFIDENTIAL or matches sensitive naming patterns."""
    if column is not None:
        level = column.classification_level
        level_val = level.value if isinstance(level, ClassificationLevel) else str(level or "")
        if level_val.upper() in {ClassificationLevel.PII.value, ClassificationLevel.CONFIDENTIAL.value}:
            return True

    lower_name = (column_name or "").strip().lower()
    return any(pattern in lower_name for pattern in SENSITIVE_COLUMN_PATTERNS)


def sanitize_sample_rows(
    columns: List[CatalogColumn],
    sample_rows: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Sanitizes sample data rows before sending to any LLM:
    - Masks PII, CONFIDENTIAL, and sensitive-named columns with '***MASKED_PII***'.
    - Truncates string values longer than 120 characters for compact, deterministic prompts.
    """
    if not sample_rows:
        return []

    column_map: Dict[str, CatalogColumn] = {
        col.name.lower(): col for col in columns if col.name
    }

    sanitized: List[Dict[str, Any]] = []
    for row in sample_rows:
        if not isinstance(row, dict):
            continue
        clean_row: Dict[str, Any] = {}
        for key, value in row.items():
            col_meta = column_map.get(str(key).lower())
            if _is_sensitive_column(str(key), col_meta):
                clean_row[key] = MASKED_PII_VALUE
            elif isinstance(value, str) and len(value) > MAX_SAMPLE_STRING_LENGTH:
                clean_row[key] = value[: MAX_SAMPLE_STRING_LENGTH - 3] + "..."
            else:
                clean_row[key] = value
        sanitized.append(clean_row)

    return sanitized


class OllamaService:
    """Client for local Ollama LLM inference and health checks."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        llm_model: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
    ) -> None:
        self.base_url = (base_url or settings.OLLAMA_BASE_URL).rstrip("/")
        self.llm_model = llm_model or settings.OLLAMA_LLM_MODEL
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.OLLAMA_TIMEOUT_SECONDS
        )

    async def check_health(self) -> Dict[str, Any]:
        """Checks local Ollama availability via GET /api/tags with a 3s timeout."""
        url = f"{self.base_url}/api/tags"
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.get(url)
                response.raise_for_status()
                payload = response.json()
                models = [
                    str(m.get("name"))
                    for m in payload.get("models", [])
                    if isinstance(m, dict) and m.get("name")
                ]
                return {
                    "available": True,
                    "models": models,
                    "base_url": self.base_url,
                    "configured_model": self.llm_model,
                }
        except Exception as exc:
            logger.debug("Ollama health check failed at %s: %s", url, exc)
            return {
                "available": False,
                "models": [],
                "base_url": self.base_url,
                "configured_model": self.llm_model,
            }

    def _build_description_prompt(
        self,
        table: CatalogTable,
        columns: List[CatalogColumn],
        sample_rows: Optional[List[Dict[str, Any]]] = None,
        database_name: Optional[str] = None,
        schema_name: Optional[str] = None,
        business_context_chunks: Optional[List[str]] = None,
    ) -> str:
        """Builds a structured Persian-focused prompt for table and column description generation."""
        col_lines: List[str] = []
        for col in columns:
            flags: List[str] = []
            if col.is_primary_key:
                flags.append("PK")
            if col.is_foreign_key:
                fk_target = ""
                if col.referenced_table and col.referenced_column:
                    fk_target = f" -> {col.referenced_table}.{col.referenced_column}"
                elif col.referenced_table:
                    fk_target = f" -> {col.referenced_table}"
                flags.append(f"FK{fk_target}")
            if not col.is_nullable:
                flags.append("NOT NULL")

            flag_str = f" [{', '.join(flags)}]" if flags else ""
            src_desc = f" | توضیح مبدأ: {col.source_description}" if col.source_description else ""
            col_lines.append(f"- {col.name} ({col.raw_data_type or col.data_type}){flag_str}{src_desc}")

        context_parts: List[str] = [
            f"پایگاه داده: {database_name or 'نامشخص'}",
            f"اسکیما: {schema_name or 'نامشخص'}",
            f"نام جدول: {table.name}",
            f"نوع جدول: {table.table_type.value if hasattr(table.table_type, 'value') else table.table_type}",
        ]
        if table.source_description:
            context_parts.append(f"توضیح فعلی مبدأ جدول: {table.source_description}")

        prompt_sections: List[str] = [
            "شما یک دستیار هوشمند حاکمیت داده (Data Governance Copilot) برای سامانه MetaSphere هستید.",
            "بر اساس متادیتای جدول و ستون‌های زیر، یک توضیح کسب‌وکاری دقیق، مختصر و حرفه‌ای به زبان فارسی برای جدول و هر یک از ستون‌ها تولید کنید.",
            "",
            "مشخصات جدول:",
            "\n".join(context_parts),
            "",
            "ستون‌های جدول:",
            "\n".join(col_lines) if col_lines else "- (بدون ستون)",
        ]

        if business_context_chunks:
            prompt_sections.extend(
                [
                    "",
                    "Business Context (اسناد پروژه مرتبط):",
                    *[f"- {chunk}" for chunk in business_context_chunks],
                ]
            )

        if settings.AI_SAMPLING_ENABLED and sample_rows:
            limited_rows = sample_rows[: settings.AI_SAMPLE_ROWS_LIMIT]
            safe_rows = sanitize_sample_rows(columns, limited_rows)
            if safe_rows:
                prompt_sections.extend(
                    [
                        "",
                        "نمونه داده‌های پاک‌سازی‌شده (فقط برای درک بهتر معنا):",
                        json.dumps(safe_rows, ensure_ascii=False, default=str),
                    ]
                )

        prompt_sections.extend(
            [
                "",
                "خروجی باید دقیقاً یک آبجکت JSON معتبر با ساختار زیر باشد و هیچ متن اضافه‌ای خارج از JSON نداشته باشد:",
                '{',
                '  "table_description": "<توضیح فارسی مختصر جدول (حداکثر ۱۵ کلمه)>",',
                '  "columns": {',
                '    "<column_name>": ["<پیشنهاد ۱>", "<پیشنهاد ۲>", "<پیشنهاد ۳>"]',
                '  }',
                '}',
                "برای هر ستون ۲ تا ۳ پیشنهاد متفاوت، کوتاه (حداکثر ۱۰ کلمه) و کاربردی به زبان فارسی در قالب آرایه ارائه دهید.",
            ]
        )
        return "\n".join(prompt_sections)

    async def _call_ollama_chat_json(self, prompt: str) -> Dict[str, Any]:
        """Executes a single /api/chat JSON request against local Ollama."""
        url = f"{self.base_url}/api/chat"
        request_body = {
            "model": self.llm_model,
            "stream": False,
            "format": "json",
            "keep_alive": "10m",
            "options": {
                "temperature": 0.3,
                "num_ctx": 2048,
                "num_predict": 380,
            },
            "messages": [
                {
                    "role": "system",
                    "content": "You are a Persian data governance assistant. Always respond strictly with valid JSON.",
                },
                {
                    "role": "user",
                    "content": prompt,
                },
            ],
        }

        timeout = httpx.Timeout(
            connect=10.0,
            read=self.timeout_seconds,
            write=15.0,
            pool=10.0,
        )

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, json=request_body)
                response.raise_for_status()
                raw_payload = response.json()
        except httpx.ConnectError as exc:
            raise OllamaServiceError(
                f"سرویس هوش مصنوعی محلی (Ollama) در آدرس {self.base_url} در دسترس نیست. لطفاً از اجرای سرویس Ollama اطمینان حاصل کنید.",
                status_code=503,
            ) from exc
        except httpx.TimeoutException as exc:
            raise OllamaServiceError(
                f"پاسخ سرویس Ollama پس از {self.timeout_seconds} ثانیه به پایان نرسید (Timeout). لطفاً وضعیت مدل «{self.llm_model}» را بررسی کنید.",
                status_code=504,
            ) from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code if exc.response is not None else 502
            if status_code == 404:
                raise OllamaServiceError(
                    f"مدل «{self.llm_model}» در سرویس Ollama یافت نشد. لطفاً دستور `ollama pull {self.llm_model}` را اجرا کنید.",
                    status_code=503,
                ) from exc
            raise OllamaServiceError(
                f"خطا از سرویس Ollama (کد وضعیت {status_code}). لطفاً لاگ‌های Ollama را بررسی کنید.",
                status_code=502,
            ) from exc
        except Exception as exc:
            raise OllamaServiceError(
                f"خطای غیرمنتظره در ارتباط با سرویس Ollama: {exc}",
                status_code=502,
            ) from exc

        message_content = ""
        if isinstance(raw_payload, dict):
            message_obj = raw_payload.get("message")
            if isinstance(message_obj, dict):
                message_content = str(message_obj.get("content") or "").strip()

        if not message_content:
            raise OllamaServiceError(
                "پاسخ دریافتی از سرویس Ollama خالی یا نامعتبر است.",
                status_code=502,
            )

        try:
            parsed = json.loads(message_content)
        except json.JSONDecodeError as exc:
            raise OllamaServiceError(
                "پاسخ سرویس Ollama در قالب JSON معتبر نبود. لطفاً مجدداً تلاش کنید.",
                status_code=502,
            ) from exc

        if not isinstance(parsed, dict):
            raise OllamaServiceError(
                "ساختار JSON دریافتی از سرویس Ollama نامعتبر است.",
                status_code=502,
            )

        table_desc = parsed.get("table_description")
        cols_dict = parsed.get("columns")

        normalized_cols: Dict[str, List[str]] = {}
        if isinstance(cols_dict, dict):
            for k, v in cols_dict.items():
                suggestions: List[str] = []
                if isinstance(v, list):
                    for item in v:
                        text = str(item).strip() if item is not None else ""
                        if text and text not in suggestions:
                            suggestions.append(text)
                        if len(suggestions) >= 3:
                            break
                elif v is not None and str(v).strip():
                    suggestions.append(str(v).strip())
                if suggestions:
                    normalized_cols[str(k)] = suggestions

        return {
            "table_description": str(table_desc).strip() if table_desc else "",
            "columns": normalized_cols,
        }

    async def generate_chat(
        self,
        messages: List[Dict[str, str]],
        response_format: str = "json",
    ) -> Dict[str, Any]:
        """Executes a /api/chat request against local Ollama and returns the raw JSON payload."""
        url = f"{self.base_url}/api/chat"
        request_body = {
            "model": self.llm_model,
            "stream": False,
            "format": response_format,
            "messages": messages,
        }
        timeout = httpx.Timeout(
            connect=10.0,
            read=self.timeout_seconds,
            write=15.0,
            pool=10.0,
        )
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, json=request_body)
                response.raise_for_status()
                return response.json()
        except httpx.ConnectError as exc:
            raise OllamaServiceError(
                f"سرویس هوش مصنوعی محلی (Ollama) در آدرس {self.base_url} در دسترس نیست.",
                status_code=503,
            ) from exc
        except httpx.TimeoutException as exc:
            raise OllamaServiceError(
                f"پاسخ سرویس Ollama پس از {self.timeout_seconds} ثانیه به پایان نرسید (Timeout).",
                status_code=504,
            ) from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code if exc.response is not None else 502
            if status_code == 404:
                raise OllamaServiceError(
                    f"مدل «{self.llm_model}» در سرویس Ollama یافت نشد. لطفاً دستور `ollama pull {self.llm_model}` را اجرا کنید.",
                    status_code=503,
                ) from exc
            raise OllamaServiceError(
                f"خطا از سرویس Ollama (کد وضعیت {status_code}).",
                status_code=502,
            ) from exc
        except Exception as exc:
            raise OllamaServiceError(
                f"خطای غیرمنتظره در ارتباط با سرویس Ollama: {exc}",
                status_code=502,
            ) from exc

    async def generate_table_and_column_descriptions(
        self,
        table: CatalogTable,
        columns: List[CatalogColumn],
        sample_rows: Optional[List[Dict[str, Any]]] = None,
        database_name: Optional[str] = None,
        schema_name: Optional[str] = None,
        on_progress: Optional[Any] = None,
        business_context_chunks: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Calls local Ollama /api/chat (stream=False, format='json') to generate Persian
        table and column descriptions, batching wide tables (5 cols/batch) with bounded
        concurrency (Semaphore(3)) to avoid LLM timeouts.
        """
        import asyncio

        batch_size = 5
        if len(columns) <= batch_size:
            prompt = self._build_description_prompt(
                table=table,
                columns=columns,
                sample_rows=sample_rows,
                database_name=database_name,
                schema_name=schema_name,
                business_context_chunks=business_context_chunks,
            )
            res = await self._call_ollama_chat_json(prompt)
            if on_progress is not None:
                await on_progress(len(columns))
            return res

        # Run batches sequentially (Semaphore(1)) so local Ollama on CPU does not
        # queue parallel requests and hit read timeouts, and on_progress never races.
        sem = asyncio.Semaphore(1)
        batches = [columns[idx : idx + batch_size] for idx in range(0, len(columns), batch_size)]
        completed = 0

        async def _run_batch(batch_idx: int, batch_cols: List[CatalogColumn]) -> Dict[str, Any]:
            nonlocal completed
            prompt = self._build_description_prompt(
                table=table,
                columns=batch_cols,
                sample_rows=sample_rows if batch_idx == 0 else None,
                database_name=database_name,
                schema_name=schema_name,
                business_context_chunks=business_context_chunks,
            )
            async with sem:
                res = await self._call_ollama_chat_json(prompt)
            completed += len(batch_cols)
            if on_progress is not None:
                await on_progress(completed)
            return res

        results = await asyncio.gather(*[_run_batch(i, b) for i, b in enumerate(batches)])

        merged_table_desc = ""
        merged_columns: Dict[str, List[str]] = {}
        for batch_result in results:
            if not merged_table_desc and batch_result.get("table_description"):
                merged_table_desc = batch_result["table_description"]
            merged_columns.update(batch_result.get("columns") or {})

        return {
            "table_description": merged_table_desc,
            "columns": merged_columns,
        }
