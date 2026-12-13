import asyncio
from supabase import Client, create_client
from backend.app.config import get_settings

settings = get_settings()


class StorageService:
    def __init__(self) -> None:
        self._client: Client = create_client(
            settings.SUPABASE_URL,
            settings.SUPABASE_SERVICE_ROLE_KEY,
        )
        self.bucket = settings.SUPABASE_BUCKET

    async def upload_bytes(
        self,
        path: str,
        data: bytes,
        content_type: str = "application/octet-stream",
        upsert: bool = True,
    ) -> str:
        def _upload() -> None:
            self._client.storage.from_(self.bucket).upload(
                path=path,
                file=data,
                file_options={
                    "content-type": content_type,
                    "upsert": str(upsert).lower(),
                },
            )

        await asyncio.to_thread(_upload)
        return path

    async def download_bytes(self, path: str) -> bytes:
        def _download() -> bytes:
            return self._client.storage.from_(self.bucket).download(path)

        return await asyncio.to_thread(_download)

    async def remove_files(self, paths: list[str]) -> int:
        if not paths:
            return 0

        def _remove() -> list[dict]:
            return self._client.storage.from_(self.bucket).remove(paths)

        removed = await asyncio.to_thread(_remove)
        return len(removed)

    async def get_signed_url(self, path: str, expires_in: int = 3600) -> str:
        def _sign() -> str:
            res = self._client.storage.from_(self.bucket).create_signed_url(
                path=path,
                expires_in=expires_in,
            )
            return res["signedURL"]

        return await asyncio.to_thread(_sign)

    async def bucket_exists(self) -> bool:
        def _check() -> bool:
            buckets = self._client.storage.list_buckets()
            return any(b.name == self.bucket for b in buckets)

        return await asyncio.to_thread(_check)


storage_service = StorageService()