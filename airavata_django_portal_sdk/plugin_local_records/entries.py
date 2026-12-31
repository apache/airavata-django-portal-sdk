"""Applications, clusters and group resource profiles: Airavata's objects as they are, by their ID."""
from airavata.model.appcatalog.appdeployment.ttypes import (
    ApplicationDeploymentDescription,
    ApplicationModule
)
from airavata.model.appcatalog.appinterface.ttypes import (
    ApplicationInterfaceDescription
)
from airavata.model.appcatalog.computeresource.ttypes import (
    ComputeResourceDescription
)
from airavata.model.appcatalog.groupresourceprofile.ttypes import (
    GroupResourceProfile
)

from .convert import from_json, to_json
from .models import Entry

# kind: (class, the field with its ID)
KINDS = {
    Entry.Kind.MODULE: (ApplicationModule, 'appModuleId'),
    Entry.Kind.INTERFACE: (ApplicationInterfaceDescription, 'applicationInterfaceId'),
    Entry.Kind.DEPLOYMENT: (ApplicationDeploymentDescription, 'appDeploymentId'),
    Entry.Kind.CLUSTER: (ComputeResourceDescription, 'computeResourceId'),
    Entry.Kind.PROFILE: (GroupResourceProfile, 'groupResourceProfileId'),
}


def load(entry):
    cls, id_field = KINDS[entry.kind]
    return from_json(cls, {**entry.data, id_field: entry.entry_id})


def get(kind, entry_id):
    return load(Entry.objects.get(kind=kind, entry_id=entry_id))


def every(kind):
    return [load(entry) for entry in Entry.objects.filter(kind=kind)]


def save(kind, entry_id, value):
    Entry.objects.update_or_create(entry_id=entry_id, kind=kind, defaults={'data': to_json(value)})
    return entry_id
