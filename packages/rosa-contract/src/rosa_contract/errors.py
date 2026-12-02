"""Errors raised when a dataset breaks the contract."""

import pickle


class ContractError(Exception):
    """A dataset, or one of its files, breaks the contract."""


class ManifestError(ContractError):
    """The manifest is missing or does not match the schema."""


class UnknownVersionError(ContractError):
    """The dataset's contract major version is not one this package knows."""


class UnsafePickleError(ContractError, pickle.UnpicklingError):
    """A pickle holds a type the restricted unpickler does not allow."""
