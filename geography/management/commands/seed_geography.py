"""Idempotently seed Rwanda's 30 districts and 5 provinces."""
from django.core.management.base import BaseCommand
from geography.models import District


DISTRICTS = {
    "Kigali City": "Gasabo Kicukiro Nyarugenge",
    "Eastern Province": "Bugesera Gatsibo Kayonza Kirehe Ngoma Nyagatare Rwamagana",
    "Northern Province": "Burera Gakenke Gicumbi Musanze Rulindo",
    "Southern Province": "Gisagara Huye Kamonyi Muhanga Nyamagabe Nyanza Nyaruguru Ruhango",
    "Western Province": "Karongi Ngororero Nyabihu Nyamasheke Rubavu Rusizi Rutsiro",
}


class Command(BaseCommand):
    help = "Create Rwanda's provinces and districts."
    def handle(self, *args, **options):
        for province, names in DISTRICTS.items():
            for name in names.split():
                District.objects.update_or_create(name=name, defaults={"province": province})
        self.stdout.write(self.style.SUCCESS(f"Seeded {District.objects.count()} districts."))
