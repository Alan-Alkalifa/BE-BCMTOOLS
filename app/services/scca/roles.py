"""Sign-off step titles. The steps, their order and titles come from each SCCA's
configuration version (config.py); these V4.2 titles are the fallback for codes no version has.
"""

ROLE_TITLES = {
    "system_user_lead": "Assessment by System User/ User Lead",
    "it_support_pic": "Assessment by IT Support PIC",
    "bcm_reviewer": "Reviewed by BCM Reviewer",
    "enterprise_architecture": "Reviewed by Enterprise Architecture",
    "service_level_mgmt": "Reviewed by Service Level Mgt.",
    "app_owner_d2": "Approved by Application Owner/ Business Unit D-2",
    "app_owner_d1": "Approved by Application Owner/ Business Unit D-1",
    "it_support_approval": "Approved by IT Support",
    "bcm_acknowledgement": "Acknowledged by BCM",
}


def role_title(role: str | None, assessment=None) -> str:
    """The step's title in the SCCA's version, else in the newest published version."""
    if not role:
        return ""
    from . import config

    if assessment is not None:
        step = config.for_assessment(assessment).step(role)
        if step is not None:
            return step.title
    title = config.step_title(role)
    return title if title != role else ROLE_TITLES.get(role, role)
