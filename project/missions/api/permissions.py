"""Who may change what (see the access-policy table in docs/API.md)."""
from rest_framework import permissions

from missions.models import Scenario


class IsOwnerOrStaff(permissions.BasePermission):
    """Unsafe methods on an object are limited to its owner (or staff)."""

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        owner = obj.owner if isinstance(obj, Scenario) else (obj.created_by or obj.scenario.owner)
        return bool(request.user.is_staff or (owner and owner == request.user))
