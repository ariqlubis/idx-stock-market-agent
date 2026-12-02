import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager

from google.api_core.exceptions import GoogleAPIError, ResourceExhausted
from google.auth.exceptions import GoogleAuthError
from google.cloud import firestore

from idx_research_agent.config import Settings
from idx_research_agent.storage.store import Document, Store, StoreError, Usage

TIMEOUT_SECONDS = 30


class FirestoreDocuments:
    def __init__(self, client: firestore.Client) -> None:
        self.client = client
        self.usage = Usage()

    def get(self, paths: Sequence[str]) -> list[Document | None]:
        if not paths:
            return []
        references = [self.client.document(path) for path in paths]
        with _explained():
            snapshots = list(self.client.get_all(references, timeout=TIMEOUT_SECONDS))
        self.usage.reads += len(snapshots)  # a missing document is billed as a read too
        # get_all() answers in any order.
        found = {snapshot.reference.path: snapshot.to_dict() for snapshot in snapshots}
        return [found[reference.path] for reference in references]

    def put(self, documents: Mapping[str, Document]) -> None:
        batch = self.client.batch()
        for path, document in documents.items():
            batch.set(self.client.document(path), document)
        with _explained():
            batch.commit(timeout=TIMEOUT_SECONDS)
        self.usage.writes += len(documents)

    def add(self, collection: str, document: Document) -> str:
        reference = self.client.collection(collection).document()
        with _explained():
            reference.set(document, timeout=TIMEOUT_SECONDS)
        self.usage.writes += 1
        return str(reference.id)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except ResourceExhausted as error:
        raise StoreError(f"Firestore quota or rate limit reached: {error.message}") from error
    except (GoogleAPIError, GoogleAuthError) as error:
        raise StoreError(f"Firestore failed: {error}") from error


def open_store(settings: Settings) -> Store | None:
    if settings.firestore_credentials is not None:
        path = settings.firestore_credentials
        try:
            client = firestore.Client.from_service_account_json(  # type: ignore[no-untyped-call]
                str(path)
            )
        except (OSError, ValueError) as error:
            # The error text could quote the file, which is a secret.
            raise StoreError(f"{path} is not a readable service-account key file.") from error
        return Store(FirestoreDocuments(client))
    if os.environ.get("FIRESTORE_EMULATOR_HOST"):  # read by the client library itself
        return Store(FirestoreDocuments(firestore.Client(project="demo-idx-research")))
    return None
