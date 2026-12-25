from enum import Enum


class DeploymentState(str, Enum):
    QUEUED = "queued"
    PROVISIONING = "provisioning"
    CLONING = "cloning"
    BUILDING = "building"
    DEPLOYING = "deploying"
    HEALTH_CHECKING = "health_checking"
    SUCCEEDED = "succeeded"
    FAILED = "failed"

VALID_TRANSITIONS = {
    DeploymentState.QUEUED: [DeploymentState.PROVISIONING, DeploymentState.FAILED],
    DeploymentState.PROVISIONING: [DeploymentState.CLONING, DeploymentState.FAILED],
    DeploymentState.CLONING: [DeploymentState.BUILDING, DeploymentState.FAILED],
    DeploymentState.BUILDING: [DeploymentState.DEPLOYING, DeploymentState.FAILED],
    DeploymentState.DEPLOYING: [DeploymentState.HEALTH_CHECKING, DeploymentState.FAILED],
    DeploymentState.HEALTH_CHECKING: [DeploymentState.SUCCEEDED, DeploymentState.FAILED],
    DeploymentState.SUCCEEDED: [DeploymentState.PROVISIONING],
    DeploymentState.FAILED: [DeploymentState.PROVISIONING]
}