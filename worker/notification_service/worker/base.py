import abc
import logging

logger = logging.getLogger(__name__)

class BaseWorker(abc.ABC):
    """
    Abstract Base Class for all background workers.
    """
    def __init__(self):
        self.running = False

    def start(self) -> None:
        """
        Starts the worker process.
        """
        logger.info(f"Starting {self.__class__.__name__}...")
        self.running = True
        self.run()

    def stop(self) -> None:
        """
        Stops the worker process.
        """
        logger.info(f"Stopping {self.__class__.__name__}...")
        self.running = False

    @abc.abstractmethod
    def run(self) -> None:
        """
        Main runner logic to be implemented by subclass.
        """
        pass
