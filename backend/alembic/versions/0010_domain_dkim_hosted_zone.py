"""Store the DKIM hosted zone SES assigns to each domain identity.

AWS: "The hosted zone returned in SigningHostedZone varies by AWS Region and can
differ between identities. Always use the SigningHostedZone value returned for
your identity to construct the CNAME records, rather than a hardcoded hosted
zone." The API used to hardcode ``dkim.amazonses.com``; this column carries the
zone the identity actually reported. NULL for rows created before this
migration, which fall back to the legacy value.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0010_domain_dkim_hosted_zone"
down_revision = "0009_monthly_quota"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "domains",
        sa.Column("dkim_hosted_zone", sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("domains", "dkim_hosted_zone")
