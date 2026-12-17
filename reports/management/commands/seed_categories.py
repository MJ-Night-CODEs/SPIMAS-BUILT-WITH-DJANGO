from django.core.management.base import BaseCommand
from reports.models import Category


class Command(BaseCommand):
    help = "Create standard infrastructure report categories."
    def handle(self, *args, **options):
        for name in ["Road", "Bridge", "Water system", "School", "Hospital", "Public building"]:
            Category.objects.get_or_create(name=name)
        self.stdout.write(self.style.SUCCESS(f"Seeded {Category.objects.count()} categories."))
