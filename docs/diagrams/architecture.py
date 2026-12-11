"""Architecture diagram for the coding agent platform, as code.

Regenerate after changing it:

    pip install diagrams   # also needs Graphviz: brew install graphviz / apt install graphviz
    python docs/diagrams/architecture.py

Writes docs/images/architecture.png. The numbered steps are explained in the
key inside the image, and in README.md and docs/architecture.md.

Icons come from the `diagrams` library: official Google Cloud and Kubernetes
icons, plus GitHub, JFrog and Splunk. The library has no icon for Jira,
Backstage, LiteLLM or the Claude Agent SDK, so those use generic icons. To use
a real logo, save it as icons/<name>.png next to this script (names in the
`icon()` calls below) and run the script again.
"""

from __future__ import annotations

from pathlib import Path

from diagrams import Cluster, Diagram, Edge, Node, getdiagram
from diagrams.custom import Custom
from diagrams.gcp.analytics import Pubsub
from diagrams.gcp.api import Apigee
from diagrams.gcp.compute import GPU
from diagrams.gcp.database import Firestore
from diagrams.gcp.devtools import ServiceCatalog
from diagrams.gcp.ml import VertexAI
from diagrams.gcp.network import LoadBalancing
from diagrams.gcp.security import SecretManager
from diagrams.gcp.storage import Storage
from diagrams.generic.blank import Blank
from diagrams.generic.network import Firewall
from diagrams.k8s.compute import Deployment, Pod
from diagrams.k8s.others import CRD
from diagrams.onprem.client import Users
from diagrams.onprem.monitoring import Splunk
from diagrams.onprem.registry import Jfrog
from diagrams.onprem.vcs import Github

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "images" / "architecture"

FONT = "Inter"
BOLD = "Inter SemiBold"
INK = "#202124"
BLUE = "#1a73e8"  # control flow
GREEN = "#137333"  # agent traffic
ORANGE = "#c26401"  # credentials and policy
GREY = "#5f6368"

GRAPH = {
    "fontname": BOLD,
    "fontsize": "28",
    "fontcolor": INK,
    "labelloc": "t",
    "pad": "0.5",
    "nodesep": "0.5",
    "ranksep": "0.95",
    "splines": "spline",
    "newrank": "true",
    "bgcolor": "white",
    "dpi": "130",
}
NODE = {"fontname": FONT, "fontsize": "13", "fontcolor": INK}
EDGE = {"fontname": BOLD, "fontsize": "16", "penwidth": "1.8", "arrowsize": "0.8"}

STEPS = [
    ("1", BLUE, "Jira or GitHub webhook, signature checked"),
    ("2", BLUE, "Task queued on Pub/Sub"),
    ("3", BLUE, "Worker pulls the task"),
    ("4", ORANGE, "Team, limits and skills from the catalog"),
    ("5", ORANGE, "Signing keys; mints short-lived run tokens"),
    ("6", BLUE, "Claims a sandbox, runs the agent, collects the result"),
    ("7", GREEN, "Model calls only through LiteLLM"),
    ("8", GREEN, "Git, MCP tools and packages only through the proxy"),
    ("9", GREEN, "Runner pushes the branch and opens a draft PR"),
    ("10", BLUE, "Session saved so a PR comment can resume it"),
]


def box(fill: str, border: str, title_at_bottom: bool = False) -> dict[str, str]:
    return {
        "labelloc": "b" if title_at_bottom else "t",
        "fontname": BOLD,
        "fontsize": "15",
        "fontcolor": INK,
        "bgcolor": fill,
        "pencolor": border,
        "penwidth": "1.5",
        "style": "rounded",
        "margin": "16",
        "labeljust": "l",
    }


def icon(name: str, label: str, fallback: type[Node]) -> Node:
    """A real logo from icons/<name>.png if present, else a library icon."""
    path = HERE / "icons" / f"{name}.png"
    return Custom(label, str(path)) if path.exists() else fallback(label)


def step(n: str, color: str = BLUE, style: str = "solid", **attrs: str) -> Edge:
    return Edge(label=f" {n} ", color=color, fontcolor=color, style=style, **attrs)


def step_at_head(n: str, color: str = BLUE, style: str = "solid", **attrs: str) -> Edge:
    """Like step(), with the number next to the arrowhead, clear of box titles."""
    return Edge(
        headlabel=f" {n} ",
        labeldistance="2.2",
        labelangle="-30",
        labelfontname=BOLD,
        labelfontsize="16",
        labelfontcolor=color,
        color=color,
        style=style,
        **attrs,
    )


def link(color: str = GREY, style: str = "solid", **attrs: str) -> Edge:
    return Edge(color=color, style=style, **attrs)


def hidden() -> Edge:
    return Edge(style="invis")


def columns(*cols: list[Node]) -> None:
    """Pin nodes to columns (Graphviz ranks), left to right."""
    dot = getdiagram().dot
    for col in cols:
        with dot.subgraph() as same:
            same.attr(rank="same")
            for node in col:
                same.node(node._id)


def key_label() -> str:
    """Graphviz HTML table: the numbered steps and the line colors."""
    rows = "".join(
        f'<TR><TD ALIGN="RIGHT"><FONT FACE="{BOLD}" COLOR="{color}" POINT-SIZE="15">'
        f'{n}</FONT></TD><TD ALIGN="LEFT">{text}</TD></TR>'
        for n, color, text in STEPS
    )
    lines = "".join(
        f'<TR><TD ALIGN="RIGHT"><FONT FACE="{BOLD}" COLOR="{color}" POINT-SIZE="15">'
        f'&#9472;&#9472;&#9472;</FONT></TD><TD ALIGN="LEFT">{text}</TD></TR>'
        for color, text in [
            (BLUE, "Control flow"),
            (GREEN, "Agent traffic"),
            (ORANGE, "Credentials and policy"),
        ]
    )
    return (
        '<<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="5" CELLPADDING="1">'
        f"{rows}<TR><TD> </TD><TD> </TD></TR>{lines}</TABLE>>"
    )


with Diagram(
    "Coding Agent Platform on Google Cloud",
    filename=str(OUT),
    outformat="png",
    direction="LR",
    show=False,
    graph_attr=GRAPH,
    node_attr=NODE,
    edge_attr=EDGE,
):
    with Cluster("Developer tools", graph_attr=box("#f8f9fa", "#dadce0")):
        engineers = Users("Engineers")
        backstage = icon("backstage", "Backstage\nservice catalog", ServiceCatalog)
        jira = icon("jira", "Jira Cloud\nlabel: agent-implement", ServiceCatalog)
        github_in = Github("GitHub\n/agent comment on a PR")

    with Cluster("How a run flows", graph_attr=box("#ffffff", "#dadce0")):
        key = Blank("")

    with Cluster("Google Cloud", graph_attr=box("#f8fbff", "#4285f4")):
        lb = LoadBalancing("Load Balancer\n+ Cloud Armor")

        with Cluster("Managed services", graph_attr=box("#ffffff", "#aecbfa")):
            secrets = SecretManager("Secret Manager")
            pubsub = Pubsub("Pub/Sub\ntasks + dead letter")
            firestore = Firestore("Firestore\nsessions")
            gcs = Storage("Cloud Storage\ntranscripts")

        with Cluster("Models", graph_attr=box("#ffffff", "#c58af9")):
            vllm = GPU("vLLM on GKE GPU nodes\nrestricted repos")
            vertex = VertexAI("Vertex AI\nClaude models")

        with Cluster("GKE cluster", graph_attr=box("#ffffff", "#326ce5", title_at_bottom=True)):
            with Cluster(
                "agent-platform", graph_attr=box("#e8f0fe", "#8ab4f8", title_at_bottom=True)
            ):
                api = Deployment("Webhook API")
                worker = Deployment("Worker")

            with Cluster(
                "agent-sandboxes  ·  gVisor, Spot, scales to 0",
                graph_attr=box("#e6f4ea", "#81c995", title_at_bottom=True),
            ):
                pool = CRD("Warm pool")
                sandbox = Pod("Sandbox per run\nrunner + Claude Agent SDK")

            with Cluster("ai-gateway", graph_attr=box("#fef7e0", "#fdd663", title_at_bottom=True)):
                litellm = icon("litellm", "LiteLLM\nbudgets · model routing", Deployment)

            with Cluster(
                "egress-proxy", graph_attr=box("#fce8e6", "#f28b82", title_at_bottom=True)
            ):
                proxy = Firewall("Egress proxy\nhost allowlist")

    with Cluster("Company services", graph_attr=box("#f8f9fa", "#dadce0")):
        artifactory = Jfrog("Artifactory")
        apigee = Apigee("Apigee MCP gateway\nOAuth · OPA")
        mcp = icon("jira", "MCP servers\nJira · Confluence · TFC", ServiceCatalog)
        splunk = Splunk("Audit")

    github_out = Github("GitHub\ndraft PR")

    # 1-3: in through the edge, onto the queue, to a worker.
    engineers >> link() >> [jira, github_in]
    engineers >> link(style="dashed") >> backstage
    jira >> step("1") >> lb
    github_in >> step("1") >> lb
    lb >> step("1") >> api
    api >> step("2") >> pubsub
    pubsub >> step("3") >> worker

    # 4-6: the worker resolves policy and credentials, then runs a sandbox.
    worker >> step("4", ORANGE, "dashed", constraint="false") >> backstage
    worker >> step_at_head("5", ORANGE, "dashed") >> secrets
    worker >> step_at_head("6", penwidth="2.8", weight="8") >> sandbox
    pool >> link(style="dashed") >> sandbox

    # 7-9: the agent's traffic only goes through the two gateways.
    sandbox >> step("7", GREEN, weight="4") >> litellm
    litellm >> link(GREEN) >> vertex
    litellm >> link(GREEN, "dashed") >> vllm
    sandbox >> step("8", GREEN) >> proxy
    proxy >> link(GREEN) >> [artifactory, apigee]
    apigee >> link(GREEN) >> [mcp, splunk]
    proxy >> step("9", GREEN) >> github_out

    # 10: the session outlives the sandbox.
    worker >> step("10") >> [firestore, gcs]

    # Layout only: column order, and the key's content.
    worker >> hidden() >> pool
    github_in >> hidden() >> key
    columns(
        [jira, github_in, backstage, key],
        [lb, secrets],
        [api, pubsub],
        [worker, firestore],
        [pool, gcs],
        [sandbox, vllm],
        [litellm, proxy, vertex],
        [artifactory, apigee, github_out],
        [mcp, splunk],
    )
    getdiagram().dot.node(
        key._id,
        label=key_label(),
        shape="plain",
        image="",
        fixedsize="false",
        width="0",
        height="0",
        fontname=FONT,
        fontsize="13",
    )
