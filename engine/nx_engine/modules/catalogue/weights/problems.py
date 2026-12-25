"""What can go wrong with the files of a model, in words for the user."""

from __future__ import annotations

from nx_engine.contracts.catalogue import CatalogueError


class ModelFilesError(CatalogueError):
    """The files of this model cannot be used."""

    code = "catalogue.model_files"
    status = 422
    next_step = "Choose another model, or another version of this one."


class NotSafeError(ModelFilesError):
    """A file is not what its name says, or the model would run code of its own."""

    code = "catalogue.model_not_safe"
    next_step = "Do not use this copy. Look for a version of the model in the safetensors format."


class ChangedFileError(ModelFilesError):
    """A file does not match its digest."""

    code = "catalogue.model_file_changed"
    status = 409
    next_step = (
        "Load the model again. If it happens again, a program or a server on the way changes the "
        "file, so ask your IT team."
    )


class AddressError(CatalogueError):
    """The place that offers the model did not give it."""

    code = "catalogue.address_failed"
    status = 502
    next_step = "Check the address and your connection, then try again."


class AccessNeededError(AddressError):
    """The publisher wants accepted terms, or the address wants a token."""

    code = "catalogue.access_needed"
    status = 403


class StoppedError(CatalogueError):
    """The user stopped the work, or the app closes."""

    code = "catalogue.load_stopped"
    status = 409
    next_step = "Start it again when you need the model."
