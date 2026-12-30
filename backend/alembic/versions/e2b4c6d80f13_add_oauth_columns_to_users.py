"""add OAuth provider ids, optional password, and GitHub token storage to users

Revision ID: e2b4c6d80f13
Revises: d8e2a91c4f17
Create Date: 2026-12-30 00:00:00.000000

OAuth-only accounts have no password (hashed_password nullable). Google subject
and GitHub user id live on users so one account can link both providers and an
existing password account with the same verified email; GitHub access tokens are
stored encrypted only when the user opts into private repository access.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e2b4c6d80f13'
down_revision: Union[str, Sequence[str], None] = 'd8e2a91c4f17'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Base metadata.create_all on boot handles fresh databases; guard so
    # `alembic upgrade head` stays usable before core tables exist.
    conn = op.get_bind()
    if not sa.inspect(conn).has_table("users"):
        return

    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column("hashed_password", existing_type=sa.String(255), nullable=True)
    op.add_column("users", sa.Column("google_sub", sa.String(255), nullable=True))
    op.add_column("users", sa.Column("github_id", sa.String(255), nullable=True))
    op.add_column("users", sa.Column("github_token_encrypted", sa.Text(), nullable=True))
    op.add_column(
        "users",
        sa.Column("github_private_access", sa.Boolean(), server_default="false", nullable=False),
    )
    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)
    op.create_index("ix_users_github_id", "users", ["github_id"], unique=True)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_users_github_id", table_name="users")
    op.drop_index("ix_users_google_sub", table_name="users")
    op.drop_column("users", "github_private_access")
    op.drop_column("users", "github_token_encrypted")
    op.drop_column("users", "github_id")
    op.drop_column("users", "google_sub")
    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column("hashed_password", existing_type=sa.String(255), nullable=False)
