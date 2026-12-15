"""Keep uploaded and generated files (head office PDFs, broker statements) in the database.

One Postgres backup then holds everything, and the app runs on hosts whose disk is wiped on every deploy."""
import io
import os

from django.core.files.base import ContentFile, File
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


@deconstructible
class DatabaseStorage(Storage):
    def _model(self):
        from .models import StoredFile
        return StoredFile

    def _open(self, name, mode='rb'):
        f = self._model().objects.get(name=name)
        return File(io.BytesIO(bytes(f.content)), name=name)

    def _save(self, name, content):
        name = self.get_available_name(name)
        content.seek(0) if hasattr(content, 'seek') else None
        data = content.read()
        self._model().objects.create(name=name, content=data, size=len(data))
        return name

    def get_available_name(self, name, max_length=None):
        base, ext = os.path.splitext(name)
        n, cand = 1, name
        while self.exists(cand):
            n += 1
            cand = '%s-%d%s' % (base, n, ext)
        return cand

    def exists(self, name):
        return self._model().objects.filter(name=name).exists()

    def delete(self, name):
        self._model().objects.filter(name=name).delete()

    def size(self, name):
        return self._model().objects.values_list('size', flat=True).get(name=name)

    def url(self, name):
        return None
