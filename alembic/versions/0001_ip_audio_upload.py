"""ip_projects / ip_audio_files / ip_audio_uploads / ip_audio_upload_parts

Revision ID: 0001_ip_audio_upload
Revises:
Create Date: 2026-12-05

注意 ip_audio_files 的去重索引是「部分唯一索引」（WHERE deleted_at IS NULL）：
PostgreSQL 的唯一约束把 NULL 视作互不相等，若用普通唯一约束，软删除后的重复行与
未删除的重复行都能写进去，同项目去重就会失效。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_ip_audio_upload"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ip_projects",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("site_id", sa.String(36), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(36)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_ip_projects_org", "ip_projects", ["org_id", "deleted_at"])

    op.create_table(
        "iam_users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("site_id", sa.String(36), nullable=False),
        sa.Column("role_code", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(128), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
    )

    op.create_table(
        "ip_audio_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("site_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("ip_projects.id"), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("mime_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_backend", sa.String(16), nullable=False),
        sa.Column("bucket", sa.String(128), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("etag", sa.String(128)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(36)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "uq_ip_audio_files_project_sha256_live",
        "ip_audio_files",
        ["project_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_ip_audio_files_project", "ip_audio_files", ["project_id", "deleted_at"])

    op.create_table(
        "ip_audio_uploads",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("site_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("ip_projects.id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("mime_type", sa.String(64), nullable=False),
        sa.Column("declared_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("part_size_bytes", sa.Integer(), nullable=False),
        sa.Column("total_parts", sa.Integer(), nullable=False),
        sa.Column("upload_key", sa.String(512), nullable=False),
        sa.Column("storage_backend", sa.String(16), nullable=False),
        sa.Column("bucket", sa.String(128), nullable=False),
        sa.Column("storage_upload_id", sa.String(256)),
        sa.Column("audio_file_id", sa.String(36)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purged_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(36)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_ip_audio_uploads_pending", "ip_audio_uploads", ["status", "expires_at"])

    op.create_table(
        "ip_audio_upload_parts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("upload_id", sa.String(36), sa.ForeignKey("ip_audio_uploads.id"), nullable=False),
        sa.Column("part_number", sa.Integer(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("etag", sa.String(128)),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("upload_id", "part_number", name="uq_ip_audio_upload_parts_no"),
    )


def downgrade() -> None:
    op.drop_table("ip_audio_upload_parts")
    op.drop_index("ix_ip_audio_uploads_pending", table_name="ip_audio_uploads")
    op.drop_table("ip_audio_uploads")
    op.drop_index("ix_ip_audio_files_project", table_name="ip_audio_files")
    op.drop_index("uq_ip_audio_files_project_sha256_live", table_name="ip_audio_files")
    op.drop_table("ip_audio_files")
    op.drop_table("iam_users")
    op.drop_index("ix_ip_projects_org", table_name="ip_projects")
    op.drop_table("ip_projects")
