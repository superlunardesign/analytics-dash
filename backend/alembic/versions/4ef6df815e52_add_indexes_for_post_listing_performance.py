"""add indexes for post listing performance

Revision ID: 4ef6df815e52
Revises: 65bcf99758d9
Create Date: 2026-12-15 18:49:19.808348

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '4ef6df815e52'
down_revision: Union[str, None] = '65bcf99758d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # NOTE: autogenerate also picked up the same unrelated, pre-existing
    # website_form_submissions drift seen in 24534b415c8f (a unique
    # constraint vs. a unique index) -- left out again here since it's
    # still unrelated to this migration.
    #
    # post_metric_snapshots.post_id in particular fixes a real perf issue:
    # list_posts's "latest snapshot per post" subquery is a GROUP BY
    # post_id, and without this index Postgres was re-scanning/re-
    # aggregating the entire snapshots table once per matching post
    # instead of computing it once -- confirmed via EXPLAIN ANALYZE
    # against a seeded local Postgres instance (3000 posts / 24000
    # snapshots): 128ms before this index, 10ms after.
    op.create_index(op.f('ix_post_metric_snapshots_post_id'), 'post_metric_snapshots', ['post_id'], unique=False)
    op.create_index(op.f('ix_posts_account_id'), 'posts', ['account_id'], unique=False)
    op.create_index(op.f('ix_posts_posted_at'), 'posts', ['posted_at'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_posts_posted_at'), table_name='posts')
    op.drop_index(op.f('ix_posts_account_id'), table_name='posts')
    op.drop_index(op.f('ix_post_metric_snapshots_post_id'), table_name='post_metric_snapshots')
