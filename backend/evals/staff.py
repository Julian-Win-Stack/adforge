"""Evals drive the chat in-process, as the machine's staff account would."""

from rest_framework.test import APIClient

from accounts.auth import machine_user


def staff_client() -> APIClient:
    """An in-process API client signed in as the staff account `machine`."""
    client = APIClient()
    client.force_authenticate(machine_user())
    return client
