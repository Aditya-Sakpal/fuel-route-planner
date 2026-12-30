"""Load the fuel price CSV into the database, geocoding each truck stop offline."""

from __future__ import annotations

import csv
from collections import Counter
from decimal import Decimal
from statistics import fmean

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from planner.models import FuelStation
from planner.services.places import US_STATES, get_gazetteer


class Command(BaseCommand):
    help = (
        "Import truck stops and prices from the OPIS CSV. Stations are placed at "
        "their city's coordinates using the bundled Census gazetteer, so no "
        "geocoding API is called."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--csv",
            default=str(settings.FUEL_PLANNER["FUEL_PRICES_CSV"]),
            help="Path to the fuel price CSV (default: the file shipped in data/).",
        )

    def handle(self, *args, **options):
        try:
            with open(options["csv"], newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.DictReader(handle))
        except OSError as error:
            raise CommandError(f"Cannot read {options['csv']}: {error}") from error

        gazetteer = get_gazetteer()
        grouped: dict[int, dict] = {}
        skipped = Counter()
        unresolved = Counter()

        for row in rows:
            state = row["State"].strip().upper()
            if state not in US_STATES:
                skipped["outside the USA"] += 1  # Canadian provinces
                continue
            try:
                opis_id = int(row["OPIS Truckstop ID"])
                price = float(row["Retail Price"])
            except ValueError:
                skipped["malformed"] += 1
                continue
            if price <= 0:
                skipped["malformed"] += 1
                continue
            # The same truck stop appears once per price observation.
            station = grouped.setdefault(
                opis_id,
                {
                    "name": " ".join(row["Truckstop Name"].split()),
                    "address": " ".join(row["Address"].split()),
                    "city": " ".join(row["City"].split()),
                    "state": state,
                    "rack_id": int(row["Rack ID"]) if row["Rack ID"].strip().isdigit() else None,
                    "prices": [],
                },
            )
            station["prices"].append(price)

        stations = []
        for opis_id, station in grouped.items():
            place = gazetteer.lookup(station["city"], station["state"])
            if place is None:
                unresolved[f"{station['city']}, {station['state']}"] += 1
                continue
            stations.append(
                FuelStation(
                    opis_id=opis_id,
                    name=station["name"],
                    address=station["address"],
                    city=station["city"],
                    state=station["state"],
                    rack_id=station["rack_id"],
                    # Several observations for one stop: use their average.
                    price=Decimal(f"{fmean(station['prices']):.4f}"),
                    latitude=place.lat,
                    longitude=place.lon,
                )
            )

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations, batch_size=1000)

        self.stdout.write(self.style.SUCCESS(f"Imported {len(stations)} fuel stations."))
        for reason, count in skipped.items():
            self.stdout.write(f"Skipped {count} rows: {reason}.")
        if unresolved:
            self.stdout.write(
                self.style.WARNING(
                    f"Skipped {sum(unresolved.values())} stations in {len(unresolved)} cities "
                    "that could not be located: " + "; ".join(sorted(unresolved))
                )
            )
