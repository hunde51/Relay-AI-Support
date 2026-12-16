"""Knowledge ingestion jobs record the embedding and chunking signatures of their build

Revision ID: e9f0a1b2c3d4
Revises: d8e9f0a1b2c3
Create Date: 2026-12-16 18:00:00.000000

Doc 21, stage 3. Adds nullable columns to ``knowledge_ingestion_jobs``:

- embedding_signature (String): ``<model>@<dims>#<hash12>`` of the vectors this build wrote
- embedding_config (JSON): the full embedding descriptor (D2)
- chunking_signature (String) and chunking_config (JSON): the chunker that built it (D7)
- index ix_knowledge_ingestion_jobs_embedding_signature

No backfill: a NULL signature marks a build made before doc 21; such builds are stale and are
rebuilt by the stage 8 procedure. Downgrade drops the columns and the index. No row is deleted.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e9f0a1b2c3d4"
down_revision: Union[str, None] = "d8e9f0a1b2c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "knowledge_ingestion_jobs"
INDEX = "ix_knowledge_ingestion_jobs_embedding_signature"


def upgrade() -> None:
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column("embedding_signature", sa.String(), nullable=True))
        batch.add_column(sa.Column("embedding_config", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("chunking_signature", sa.String(), nullable=True))
        batch.add_column(sa.Column("chunking_config", sa.JSON(), nullable=True))
    op.create_index(INDEX, TABLE, ["embedding_signature"])


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("chunking_config")
        batch.drop_column("chunking_signature")
        batch.drop_column("embedding_config")
        batch.drop_column("embedding_signature")
