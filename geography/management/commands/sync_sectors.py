"""Import Rwanda sector names from the Open Admin Data public API."""
import json
from urllib.request import Request, urlopen
from django.core.management.base import BaseCommand, CommandError
from geography.models import District, Sector


API_URL = "https://api.openadmindata.org/api/v1/rw/sector.json"


class Command(BaseCommand):
    help = "Load all Rwanda sectors (416) from Open Admin Data into the local database."

    def handle(self, *args, **options):
        request = Request(API_URL, headers={"Accept": "application/json", "User-Agent": "SPIMAS/1.0 (Rwanda infrastructure reporting)"})
        try:
            # This request uses the fixed HTTPS API_URL constant above, not user input.
            with urlopen(request, timeout=15) as response:  # nosec B310
                payload = json.load(response)
        except Exception as exc:
            raise CommandError(f"Could not load sector dataset: {exc}") from exc
        rows = payload.get("data", payload) if isinstance(payload, dict) else payload
        if isinstance(rows, dict):
            rows = rows.get("sector", rows.get("entities", []))
        if not isinstance(rows, list):
            raise CommandError("The sector API returned an unexpected response.")
        districts = {d.name.casefold(): d for d in District.objects.all()}
        created = 0
        for row in rows:
            parent_name = (row.get("parent_name_en") or row.get("parent", {}).get("name", {}).get("en") or "").strip().casefold()
            sector_name = row.get("name_en") or row.get("name", {}).get("en")
            district = districts.get(parent_name)
            if district and sector_name:
                _, was_created = Sector.objects.update_or_create(district=district, name=sector_name.strip())
                created += int(was_created)
        if not Sector.objects.exists():
            sample = rows[0] if rows else payload
            raise CommandError(f"No sector records matched local districts; API record shape: {str(sample)[:500]}")
        self.stdout.write(self.style.SUCCESS(f"Imported or refreshed {Sector.objects.count()} sectors ({created} newly created)."))
