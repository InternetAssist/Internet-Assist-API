"""add recaptcha_verified to job_applications

Records whether each application passed reCAPTCHA, so status-update emails
go only to verified addresses and unverified submissions get their own
daily cap. Nullable: existing rows stay NULL (submitted before this change).

Revision ID: f1a2b3c4d5e6
Revises: e5a7c9d1f3b4
Create Date: 2026-12-17 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'f1a2b3c4d5e6'
down_revision = 'e5a7c9d1f3b4'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('job_applications', sa.Column('recaptcha_verified', sa.Boolean(), nullable=True))


def downgrade():
    op.drop_column('job_applications', 'recaptcha_verified')
