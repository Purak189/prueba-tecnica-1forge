from django.core.management.base import BaseCommand, CommandError

from apps.messaging.models import Campaign
from apps.messaging.services.dispatcher import dispatch_campaign


class Command(BaseCommand):
    help = "Dispatch pending WhatsApp campaign deliveries."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--campaign-id",
            type=int,
            default=None,
            help="Optional campaign ID to dispatch. If omitted, dispatches all campaigns.",
        )

    def handle(self, *args, **options) -> None:
        campaign_id = options["campaign_id"]
        if campaign_id is not None:
            campaign = Campaign.objects.filter(pk=campaign_id).first()
            if campaign is None:
                raise CommandError(f"Campaign {campaign_id} does not exist.")
            campaigns = [campaign]
        else:
            campaigns = list(Campaign.objects.order_by("id"))

        if not campaigns:
            self.stdout.write("No campaigns found.")
            return

        for campaign in campaigns:
            report = dispatch_campaign(campaign)
            self.stdout.write(
                f"Campaign {campaign.id}: sent={report.sent} "
                f"failed={report.failed} pending={report.pending}"
            )
