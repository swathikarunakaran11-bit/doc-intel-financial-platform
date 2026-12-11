from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import json

from backend.app.core.config import settings


@dataclass
class DocumentChunk:
    document_id: str
    document_name: str
    document_type: str
    owner_id: str
    chunk_index: int
    page_number: int
    content: str
    metadata: Dict[str, Any] = field(default_factory=dict)


class DocumentChunker:
    """Page-aware recursive text chunker with overlap and metadata attachment."""

    def __init__(
        self,
        chunk_size: int = None,
        chunk_overlap: int = None,
    ):
        self.chunk_size = max(150, chunk_size or settings.RAG_CHUNK_SIZE)
        self.chunk_overlap = max(0, min(chunk_overlap if chunk_overlap is not None else settings.RAG_CHUNK_OVERLAP, self.chunk_size // 2))

    def chunk_document(
        self,
        document_id: str,
        document_name: str,
        document_type: str,
        pages_data: List[Dict[str, Any]],
        extracted_data: Optional[Dict[str, Any]] = None,
        owner_id: str = "default",
    ) -> List[DocumentChunk]:
        chunks: List[DocumentChunk] = []
        chunk_idx = 0

        # 1. Chunk OCR / native text per page preserving page_number metadata
        for page in pages_data or []:
            page_num = int(page.get("page_number", 1))
            text = (page.get("text") or "").strip()
            if not text and page.get("lines"):
                text = "\n".join(str(line) for line in page["lines"] if line)
            if not text:
                continue

            spans = self._split_text_with_offsets(text)
            for span_text, start_char, end_char in spans:
                chunks.append(
                    DocumentChunk(
                        document_id=document_id,
                        document_name=document_name,
                        document_type=document_type,
                        owner_id=owner_id,
                        chunk_index=chunk_idx,
                        page_number=page_num,
                        content=span_text,
                        metadata={
                            "source_kind": "ocr_text",
                            "char_start": start_char,
                            "char_end": end_char,
                            "ocr_applied": bool(page.get("ocr_applied", False)),
                        },
                    )
                )
                chunk_idx += 1

        # 2. Add a concise structured-facts chunk so numeric/entity queries match reliably
        if extracted_data:
            facts_text = self._format_structured_facts(document_name, document_type, extracted_data)
            if facts_text:
                chunks.append(
                    DocumentChunk(
                        document_id=document_id,
                        document_name=document_name,
                        document_type=document_type,
                        owner_id=owner_id,
                        chunk_index=chunk_idx,
                        page_number=1,
                        content=facts_text,
                        metadata={"source_kind": "structured_fields"},
                    )
                )

        return chunks

    def _split_text_with_offsets(self, text: str) -> List[tuple[str, int, int]]:
        if len(text) <= self.chunk_size:
            return [(text, 0, len(text))]

        spans: List[tuple[str, int, int]] = []
        start = 0
        n = len(text)
        step_min = max(50, self.chunk_size - self.chunk_overlap)

        while start < n:
            end = min(n, start + self.chunk_size)
            if end < n:
                # Prefer breaking at newline or space near the end of window
                nl_pos = text.rfind("\n", start + self.chunk_size // 2, end)
                sp_pos = text.rfind(" ", start + self.chunk_size // 2, end)
                break_pos = nl_pos if nl_pos != -1 else sp_pos
                if break_pos > start:
                    end = break_pos

            piece = text[start:end].strip()
            if piece:
                spans.append((piece, start, end))

            if end >= n:
                break
            next_start = max(start + step_min, end - self.chunk_overlap)
            if next_start <= start:
                next_start = end
            start = next_start

        return spans

    @staticmethod
    def _format_structured_facts(
        document_name: str,
        document_type: str,
        extracted_data: Dict[str, Any],
    ) -> str:
        lines = [f"Structured Extracted Summary for {document_name} ({document_type}):"]
        for key, val in extracted_data.items():
            if isinstance(val, dict) and "value" in val:
                lines.append(f"- {key}: {val.get('value')}")
            elif isinstance(val, dict) and key != "line_items":
                sub = {k: (v.get("value") if isinstance(v, dict) and "value" in v else v) for k, v in val.items()}
                lines.append(f"- {key}: {json.dumps(sub, default=str)}")
            elif isinstance(val, list) and key == "line_items" and val:
                lines.append(f"- line_items ({len(val)} items): {json.dumps(val[:15], default=str)}")
            elif not isinstance(val, (dict, list)):
                lines.append(f"- {key}: {val}")
        return "\n".join(lines)
