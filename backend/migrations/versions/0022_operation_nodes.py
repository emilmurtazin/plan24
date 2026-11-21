"""Узлы маршрута: группы операций с количеством, факт по узлу.

Revision ID: 0022
Revises: 0021
"""
import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operation_nodes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("routing_id", sa.Integer(), sa.ForeignKey("routings.id"), nullable=False, index=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("per_item", sa.Float(), nullable=False, server_default="1"),
        sa.Column("map_x", sa.Float(), nullable=True),
        sa.Column("map_y", sa.Float(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("tenant_id", "routing_id", "name"),
    )
    op.create_table(
        "operation_node_items",
        sa.Column("node_id", sa.Integer(), sa.ForeignKey("operation_nodes.id"), primary_key=True),
        sa.Column("operation_id", sa.Integer(), sa.ForeignKey("operations.id"), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("qty", sa.Float(), nullable=False),
    )
    op.create_table(
        "node_facts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("order_line_id", sa.Integer(), sa.ForeignKey("order_lines.id"), nullable=False, index=True),
        sa.Column("node_id", sa.Integer(), sa.ForeignKey("operation_nodes.id"), nullable=False, index=True),
        sa.Column("fact_date", sa.Date(), nullable=False, index=True),
        sa.Column("qty", sa.Float(), nullable=False),
        sa.Column("note", sa.String(400), nullable=False, server_default=""),
        sa.Column("entered_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("tenant_id", "order_line_id", "node_id", "fact_date"),
    )
    op.create_table(
        "node_fact_effects",
        sa.Column("node_fact_id", sa.Integer(), sa.ForeignKey("node_facts.id"), primary_key=True),
        sa.Column("operation_id", sa.Integer(), sa.ForeignKey("operations.id"), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("fact_id", sa.Integer(), sa.ForeignKey("facts.id"), nullable=False),
        sa.Column("delta", sa.Float(), nullable=False),
        sa.Column("created_new", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    for t in ("node_fact_effects", "node_facts", "operation_node_items", "operation_nodes"):
        op.drop_table(t)
