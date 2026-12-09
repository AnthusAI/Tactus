"""A clock tests advance by hand, so nothing waits in real time."""


class ManualClock:
    def __init__(self, start_epoch_seconds: float = 1_000_000.0):
        self.current_epoch_seconds = start_epoch_seconds

    def __call__(self) -> float:
        return self.current_epoch_seconds

    def advance(self, seconds: float) -> None:
        self.current_epoch_seconds += seconds

    def move_to(self, epoch_seconds: float) -> None:
        self.current_epoch_seconds = epoch_seconds
