"""RA permissions (granted to roles in Administration > Roles and permissions).

- ra.access: see the RA menus, open RA and RA Branch assessments, locations and the location
  map; sign off an assessment when assigned as its signer.
- ra.edit: create and edit locations and assessments; delete what you created.
- ra.manage: BCM admin for RA: delete any location or assessment, approve or return on behalf
  of a signer, edit the crisis playbook.
- ra.crisis.declare: declare, update and close crisis events on the location map.
- ra.location.approve: approve or reject a new building, a building's deactivation and a
  declared incident, when someone else asked for it (four-eyes, like the configuration).
"""

ACCESS = "ra.access"
EDIT = "ra.edit"
MANAGE = "ra.manage"
DECLARE = "ra.crisis.declare"
APPROVE = "ra.location.approve"


def is_manager(permissions) -> bool:
    return MANAGE in (permissions or ())
