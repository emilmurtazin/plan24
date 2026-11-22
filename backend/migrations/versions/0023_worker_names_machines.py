"""Имя и фамилия работника отдельными полями; станки и допуск работников к станкам.

Revision ID: 0023
Revises: 0022
"""
import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("workers") as b:
        b.add_column(sa.Column("first_name", sa.String(length=100), nullable=False, server_default=""))
        b.add_column(sa.Column("last_name", sa.String(length=100), nullable=False, server_default=""))
    # существующие работники: первое слово — имя, остальное — фамилия (полное имя workers.name не меняется; поправить можно в «Работниках»)
    bind = op.get_bind()
    w = sa.table("workers", sa.column("id", sa.Integer), sa.column("name", sa.String), sa.column("first_name", sa.String), sa.column("last_name", sa.String))
    for wid, name in bind.execute(sa.select(w.c.id, w.c.name)).fetchall():
        parts = (name or "").split(None, 1)
        bind.execute(w.update().where(w.c.id == wid).values(first_name=(parts[0] if parts else "")[:100], last_name=(parts[1] if len(parts) > 1 else "")[:100]))
    op.create_table(
        "machines",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("work_center_id", sa.Integer(), sa.ForeignKey("work_centers.id"), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="available"),
        sa.Column("note", sa.String(400), nullable=False, server_default=""),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("tenant_id", "name"),
    )
    op.create_table(
        "worker_machines",
        sa.Column("worker_id", sa.Integer(), sa.ForeignKey("workers.id"), primary_key=True),
        sa.Column("machine_id", sa.Integer(), sa.ForeignKey("machines.id"), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    )


def downgrade() -> None:
    op.drop_table("worker_machines")
    op.drop_table("machines")
    with op.batch_alter_table("workers") as b:
        b.drop_column("last_name")
        b.drop_column("first_name")
