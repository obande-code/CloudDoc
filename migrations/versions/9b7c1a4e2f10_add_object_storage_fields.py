"""object storage for direct uploads

Revision ID: 9b7c1a4e2f10
Revises: 0a28eec95830
Create Date: 2026-11-30 12:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "9b7c1a4e2f10"
down_revision = "0a28eec95830"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A document row exists before its bytes do: the ticket reserves the row, confirmation fills
    # these in. Multipart uploads continue to set all three immediately.
    op.alter_column("documents", "size_bytes", existing_type=sa.BigInteger(), nullable=True)
    op.alter_column("documents", "checksum", existing_type=sa.String(length=80), nullable=True)
    op.alter_column("documents", "content", existing_type=sa.LargeBinary(), nullable=True)

    op.add_column(
        "documents", sa.Column("storage_bucket", sa.String(length=255), nullable=True)
    )
    op.add_column("documents", sa.Column("etag", sa.String(length=128), nullable=True))
    op.add_column(
        "documents",
        sa.Column("upload_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_documents_upload_expires_at", "documents", ["upload_expires_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_documents_upload_expires_at", table_name="documents")
    op.drop_column("documents", "upload_expires_at")
    op.drop_column("documents", "etag")
    op.drop_column("documents", "storage_bucket")

    # Unconfirmed direct uploads have no bytes to fall back on.
    op.execute("DELETE FROM documents WHERE content IS NULL")
    op.alter_column("documents", "content", existing_type=sa.LargeBinary(), nullable=False)
    op.alter_column("documents", "checksum", existing_type=sa.String(length=80), nullable=False)
    op.alter_column("documents", "size_bytes", existing_type=sa.BigInteger(), nullable=False)
