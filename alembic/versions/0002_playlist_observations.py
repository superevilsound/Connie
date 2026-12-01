"""Track-scoped Cyanite matches, playlist observations and manual submissions."""
from alembic import op
from connie.db.models import CyanitePlaylistMatch, ManualSubmission, PlaylistInsight

revision = "0002"
down_revision = "0001"
branch_labels = depends_on = None


def upgrade():
    for model in (CyanitePlaylistMatch, PlaylistInsight, ManualSubmission):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    for model in (ManualSubmission, PlaylistInsight, CyanitePlaylistMatch):
        model.__table__.drop(op.get_bind(), checkfirst=True)
