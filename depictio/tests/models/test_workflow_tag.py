"""A workflow's tag when its catalog is still a mapping (a project file's)."""

from depictio.models.models.workflows import Workflow, WorkflowCatalog


def tag(**values):
    return Workflow.generate_workflow_tag(dict(values))["workflow_tag"]


def test_a_catalog_mapping_names_an_nf_core_workflow():
    assert tag(name="viralrecon", catalog={"name": "nf-core"}) == "nf-core/viralrecon"


def test_a_catalog_model_still_does():
    assert (
        tag(
            name="viralrecon",
            catalog=WorkflowCatalog(name="nf-core", url="https://nf-co.re/viralrecon"),
        )
        == "nf-core/viralrecon"
    )


def test_another_catalog_leaves_the_tag_alone():
    assert tag(name="x", catalog={"name": "other"}, workflow_tag="mine") == "mine"
