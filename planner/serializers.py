from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    """Input for the route planner: two locations inside the USA."""

    start = serializers.CharField(
        max_length=200,
        help_text='Start location: "City, ST", a street address, or "lat,lon".',
    )
    finish = serializers.CharField(
        max_length=200,
        help_text='Finish location: "City, ST", a street address, or "lat,lon".',
    )
