import abc
from ..notifications.models import EmailPayload

class BaseProvider(abc.ABC):
    """
    Abstract Base Class for notification delivery providers.
    """
    @abc.abstractmethod
    def send(self, payload: EmailPayload) -> bool:
        """
        Sends the email payload. Returns True if successful, False otherwise.
        """
        pass
