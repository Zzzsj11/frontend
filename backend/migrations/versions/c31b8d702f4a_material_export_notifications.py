"""Publish committed material export state changes."""

from alembic import op

revision = "c31b8d702f4a"
down_revision = "9b6d2e4a7c10"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
        CREATE FUNCTION notify_material_export_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_notify('material_export_events', NEW.id::text);
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER material_export_change
        AFTER INSERT OR UPDATE ON material_exports
        FOR EACH ROW EXECUTE FUNCTION notify_material_export_change()
    """)


def downgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP TRIGGER material_export_change ON material_exports")
    op.execute("DROP FUNCTION notify_material_export_change()")
