# mypy: disable-error-code="empty-body"
"""Records of the buddies: what their library sent to the agent, captured by the proxy."""

from collections.abc import Callable, Iterable, Iterator

from utils._weblog import GrpcResponse, HttpResponse
from utils.dd_types import DataDogLibrarySpan, DataDogLibraryTrace


class BuddyRecord:
    """What a buddy's library sent. Same methods as `utils.components.weblog.record` and its `traces` part."""

    def get_data(self, path_filters: Iterable[str] | str | None = None) -> Iterator[dict]: ...

    def get_traces(
        self, request: HttpResponse | GrpcResponse | None = None
    ) -> Iterator[tuple[dict, DataDogLibraryTrace]]: ...

    def get_spans(
        self, request: HttpResponse | None = None, *, full_trace: bool = False
    ) -> Iterator[tuple[dict, DataDogLibraryTrace, DataDogLibrarySpan]]: ...

    def get_root_spans(
        self, request: HttpResponse | None = None
    ) -> Iterator[tuple[DataDogLibraryTrace, DataDogLibrarySpan]]: ...

    def get_root_span(self, request: HttpResponse) -> DataDogLibrarySpan: ...

    def validate_one_span(
        self,
        request: HttpResponse | None = None,
        *,
        validator: Callable[[DataDogLibrarySpan], bool],
        full_trace: bool = False,
    ) -> None: ...

    def validate_all_spans(
        self,
        request: HttpResponse | None = None,
        *,
        validator: Callable[[DataDogLibrarySpan], None],
        full_trace: bool = False,
        allow_no_data: bool = False,
    ) -> None: ...

    def assert_trace_exists(self, request: HttpResponse, span_type: str | None = None) -> None: ...


python: BuddyRecord
nodejs: BuddyRecord
java: BuddyRecord
ruby: BuddyRecord
golang: BuddyRecord

__all__ = ["BuddyRecord", "golang", "java", "nodejs", "python", "ruby"]
