"""Notifications lead somewhere and are read per person

Revision ID: c5f8a1d3e7b2
Revises: b4e7c2a9d1f3

* ``notifications.link``: the portal page a notification opens (e.g. ``/tickets/TKT-…``).
* ``notification_reads``: one row per person who read a notification. Company-wide
  notifications used to have one ``read_at`` for everybody, so one person reading one hid it
  from the whole team. Existing reads are carried over: a personal one to its person, a
  company-wide one to every member of the company at upgrade time.
"""

import sqlalchemy as sa
from alembic import op

revision = "c5f8a1d3e7b2"
down_revision = "b4e7c2a9d1f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("notifications", sa.Column("link", sa.String(length=500), nullable=True))
    op.create_table(
        "notification_reads",
        sa.Column("notification_id", sa.String(), sa.ForeignKey("notifications.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("organization_id", sa.String(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("read_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("notification_id", "user_id"),
    )
    op.create_index("ix_notification_reads_user_id", "notification_reads", ["user_id"])
    op.execute("""
        INSERT INTO notification_reads (notification_id, user_id, organization_id, read_at)
        SELECT n.id, n.user_id, n.organization_id, n.read_at
        FROM notifications n
        WHERE n.read_at IS NOT NULL AND n.user_id IS NOT NULL
    """)
    op.execute("""
        INSERT INTO notification_reads (notification_id, user_id, organization_id, read_at)
        SELECT n.id, u.id, n.organization_id, n.read_at
        FROM notifications n JOIN users u ON u.organization_id = n.organization_id
        WHERE n.read_at IS NOT NULL AND n.user_id IS NULL
    """)


def downgrade() -> None:
    # A personal read goes back to read_at; company-wide ones keep the read_at they had.
    op.execute("""
        UPDATE notifications SET read_at = r.read_at
        FROM notification_reads r
        WHERE r.notification_id = notifications.id AND r.user_id = notifications.user_id
          AND notifications.read_at IS NULL
    """)
    op.drop_index("ix_notification_reads_user_id", table_name="notification_reads")
    op.drop_table("notification_reads")
    op.drop_column("notifications", "link")
