from django.core.management.base import BaseCommand
from reports.models import Tag


class Command(BaseCommand):
    help = "Create the standard report tags."
    def handle(self, *args, **options):
        for name in ["Blocks traffic", "Flooding", "Injury risk", "Near a school", "No clean water", "Power cut"]:
            Tag.objects.get_or_create(name=name)
        self.stdout.write(self.style.SUCCESS(f"There are now {Tag.objects.count()} tags."))
