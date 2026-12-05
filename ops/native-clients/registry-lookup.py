"""Resolve exact release references using the stock authenticated registry."""
def lookup(stock, reference, *, allowed_repositories, allow_absent=False):
    repository, name = stock.checked_reference(reference)
    authority = stock.REGISTRY + '/' + repository
    if authority not in allowed_repositories:
        raise ValueError('registry_lookup_repository_not_allowed')
    client = stock.Registry()
    try:
        digest = client.head_manifest(repository, name)
        if digest is None:
            if allow_absent:
                return None
            raise ValueError('registry_tag_absent')
        if '@' in reference and digest != name:
            raise ValueError('registry_immutable_reference_changed')
        # The digest response header alone is not an immutable proof. Reopen
        # the actual manifest bytes, then ensure the original tag still agrees.
        manifest = client.read_manifest(repository, digest)
        if manifest['mediaType'] not in (stock.OCI_MANIFEST, stock.DOCKER_MANIFEST,
                                        stock.OCI_INDEX, stock.DOCKER_INDEX):
            raise ValueError('registry_lookup_media_type_unsupported')
        if client.head_manifest(repository, name) != digest:
            raise ValueError('registry_tag_changed_during_lookup')
        return authority + '@' + digest
    finally:
        client.close()
