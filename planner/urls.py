from django.urls import path

from .views import MapView, RoutePlanView

app_name = "planner"

urlpatterns = [
    path("", MapView.as_view(), name="map"),
    path("api/route/", RoutePlanView.as_view(), name="route"),
]
