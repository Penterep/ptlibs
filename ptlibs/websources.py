import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from urllib.parse import unquote, urlsplit

import filelock

from ptlibs.ptpathtypedetector import PtPathTypeDetector


class WebSources:
    """
    Removes previously sent duplicates and nodes over the template limit from the nodes of penterepTools results.

    websources.json maps the URL of every webSource sent so far to its actions and their webInput names, e.g.
    {"https://www.example.com/login.php": {"actions": [{"name": "POST login=&password=", "webHttpMethod": "webHttpMethodPost", "inputs": ["login", "password"]}]}}
    """

    FILE_NAME = "websources.json"
    SOURCE_TYPE = "webSource"
    ACTION_TYPE = "webPageAction"
    INPUT_TYPE = "webInput"
    TEMPLATE_LIMIT = 10
    SLUG_MIN_WORDS = 3
    HASH_LENGTHS = (32, 40, 64, 128)
    GUID_PATTERN = r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"
    ACTION_WORDS = frozenset("""
        activate add approve archive assign block cancel change checkout clear clone close compare confirm copy create
        deactivate delete detail details disable download duplicate edit enable execute export filter find import insert
        invite join list lock login logoff logout merge modify move new open order pay preview print process publish
        register reject remove rename renew reorder reply report reset restore run save search send share show signin
        signout signup sort start stop submit subscribe transfer unblock unlock unsubscribe update upgrade upload
        validate verify view vote

        aktivovat archivovat deaktivovat editace editovat filtrovat hledani hledat koupit kopirovat nahrat nova nove novy
        objednat objednavka obnovit odebrat odeslat odhlaseni odhlasit odstranit otevrit platba potvrdit prejmenovat
        presunout pridat prihlaseni prihlasit publikovat registrace registrovat schvalit sdilet smazat stahnout tisk
        tisknout ulozit uprava upravit vlozit vyhledat vyhledavani vymazat vypis vypnout vytvorit zablokovat zamitnout
        zaplatit zapnout zavrit zmenit zobrazit zrusit

        editacia hladanie hladat kupit odhlasenie odobrat odoslat otvorit premenovat presunut prihlasenie registracia
        stiahnut tlac tlacit vyhladat vyhladavanie vypnut zamietnut zapnut zatvorit zdielat zmazat
    """.split())

    def __init__(self, directory: str, limit: int = TEMPLATE_LIMIT):
        """
        Args:
            directory (str): The directory of websources.json, e.g. the temp directory of ptmanager.
            limit (int, optional): The most webSources with the same template that are sent, and the same for actions.
                Defaults to TEMPLATE_LIMIT.
        """
        self.directory = directory
        self.file_path = os.path.join(directory, self.FILE_NAME)
        self.limit = limit
        self.path_type_detector = PtPathTypeDetector()

    def filter_nodes(self, nodes: list[dict]) -> list[dict]:
        """
        Removes the actions sent before and the nodes over the template limit from the given nodes and adds the new
        webSources and actions left to websources.json.

        Args:
            nodes (list[dict]): The nodes of the results returned by a penterepTool.

        Returns:
            list[dict]: The given nodes without the removed ones, in the original order.

        Note:
            An action was sent before if websources.json has an action with the same webHttpMethod and the same
            webInput names for the URL of its webSource. Such action is removed together with its webInput nodes.
            A new webSource is removed together with all the nodes under it if the limit of webSources with its template
            (see get_source_template) was sent already. A new action is removed together with its webInput nodes if the
            limit of actions with its template was sent already. The template of an action is the template of its webSource,
            its webHttpMethod and its webInput names. A webSource sent before is not counted again and is never removed for
            its template. The first nodes in the given order are kept, every parent before its children.
            A webSource whose action was removed is removed too if no other node is left under it, so the parent
            of every remaining node is kept. Nodes without any webSource are returned unchanged and websources.json
            is not created. The file is locked while it is read and written, so tools finishing at the same time
            do not overwrite each other's records.
        """

        if not any(node["type"] == self.SOURCE_TYPE for node in nodes):
            return nodes
        os.makedirs(self.directory, exist_ok=True)
        with filelock.FileLock(self.file_path + ".lock"):
            websources = self._load()
            removed_keys = self._get_removed_keys(nodes, websources)
            self._save(websources)
        return [node for node in nodes if node["key"] not in removed_keys]

    def get_source_template(self, url: str) -> str:
        """
        Returns the template of the given webSource URL, which the URLs of the same kind of page share.

        Args:
            url (str): The URL of a webSource.

        Returns:
            str: The URL with every path segment generalized, e.g. https://www.example.com/clanky/{slug}
                for https://www.example.com/clanky/1221--Zabrante-zneuziti-svych-dat.

        Note:
            An image becomes {image}. A GUID or a hexadecimal hash becomes {id}, keeping its extension. A segment of at least
            SLUG_MIN_WORDS words separated by - or _ becomes {slug}, keeping its extension, unless one of the words is
            in ACTION_WORDS. In any other segment every number becomes {id} and the rest is kept, e.g. product-{id}.html,
            so names of one or two words, such as edit or hack-forum, never share a template.
        """

        parsed_url = urlsplit(url)
        segments = [segment for segment in parsed_url.path.split("/") if segment]
        return f"{parsed_url.scheme}://{parsed_url.netloc}" + "".join(f"/{self._get_segment_template(segment)}" for segment in segments)

    def _get_segment_template(self, segment: str) -> str:
        """Returns the template of one path segment, see get_source_template"""
        if self.path_type_detector.get_type(segment.lower()) == "webSourceTypeImage":
            return "{image}"
        stem, extension = self._split_extension(unquote(segment))
        if re.fullmatch(self.GUID_PATTERN, stem) or (len(stem) in self.HASH_LENGTHS and re.fullmatch(r"[0-9a-fA-F]+", stem)):
            return "{id}" + extension
        words = [word for word in re.split(r"[-_]+", stem) if word]
        if len(words) >= self.SLUG_MIN_WORDS and not any(self._get_plain_word(word) in self.ACTION_WORDS for word in words):
            return "{slug}" + extension
        return re.sub(r"[0-9]+", "{id}", stem) + extension

    def _split_extension(self, name: str) -> tuple[str, str]:
        """Returns the name without its extension and the extension with its dot, or the name and an empty extension"""
        stem, dot, extension = name.rpartition(".")
        if stem and re.fullmatch(r"[A-Za-z0-9]{1,5}", extension):
            return stem, dot + extension
        return name, ""

    def _get_plain_word(self, word: str) -> str:
        """Returns the word in lowercase without diacritics, as in ACTION_WORDS"""
        return unicodedata.normalize("NFKD", word).encode("ascii", "ignore").decode().lower()

    def _get_removed_keys(self, nodes: list[dict], websources: dict) -> set[str]:
        """Returns the keys of the nodes to remove and adds the new webSources and actions left to websources"""
        children = defaultdict(list)
        for node in nodes:
            children[node["parent"]].append(node)
        sent_action_ids = {url: {self._get_action_id(action) for action in source["actions"]} for url, source in websources.items()}
        source_templates = {url: self.get_source_template(url) for url in websources}
        source_counts = Counter(source_templates.values())
        action_counts = Counter(self._get_action_template(source_templates[url], action) for url, source in websources.items() for action in source["actions"])

        removed_keys = set()
        sources_with_removed_action = {}
        for source in self._get_sources_parents_first(nodes):
            if source["key"] in removed_keys:
                continue
            url = source["properties"]["url"]
            if url not in websources:
                template = self.get_source_template(url)
                if source_counts[template] >= self.limit:
                    removed_keys.update(self._get_subtree_keys(source, children))
                    continue
                source_counts[template] += 1
                source_templates[url] = template
                websources[url] = {"actions": []}
            actions = websources[url]["actions"]
            for action in (node for node in children[source["key"]] if node["type"] == self.ACTION_TYPE):
                inputs = [node for node in children[action["key"]] if node["type"] == self.INPUT_TYPE]
                record = {
                    "name": action["properties"]["name"],
                    "webHttpMethod": action["properties"]["webHttpMethod"],
                    "inputs": sorted(node["properties"]["name"] for node in inputs),
                }
                if self._get_action_id(record) in sent_action_ids.get(url, ()):
                    removed_keys.update(node["key"] for node in [action, *inputs])
                    sources_with_removed_action[source["key"]] = source
                elif self._get_action_id(record) not in map(self._get_action_id, actions):
                    template = self._get_action_template(source_templates[url], record)
                    if action_counts[template] >= self.limit:
                        removed_keys.update(node["key"] for node in [action, *inputs])
                        sources_with_removed_action[source["key"]] = source
                    else:
                        action_counts[template] += 1
                        actions.append(record)
        return removed_keys | self._get_removable_sources(nodes, sources_with_removed_action, removed_keys)

    def _get_sources_parents_first(self, nodes: list[dict]) -> list[dict]:
        """Returns the webSource nodes in the given order, except that every parent is before its children"""
        parents = {node["key"]: node["parent"] for node in nodes}

        def get_depth(key: str) -> int:
            depth, seen = 0, {key}
            while parents.get(key) in parents and parents[key] not in seen:
                key = parents[key]
                seen.add(key)
                depth += 1
            return depth

        return sorted((node for node in nodes if node["type"] == self.SOURCE_TYPE), key=lambda node: get_depth(node["key"]))

    def _get_subtree_keys(self, node: dict, children: dict) -> set[str]:
        """Returns the keys of the given node and of all the nodes under it"""
        keys, stack = set(), [node]
        while stack:
            node = stack.pop()
            if node["key"] not in keys:
                keys.add(node["key"])
                stack.extend(children[node["key"]])
        return keys

    def _get_removable_sources(self, nodes: list[dict], sources: dict[str, dict], removed_keys: set[str]) -> set[str]:
        """Returns the keys of the given webSources with no node left under them, going from the leaves up"""
        left_children = Counter(node["parent"] for node in nodes if node["key"] not in removed_keys)
        removable = set()
        stack = [key for key in sources if not left_children[key]]
        while stack:
            key = stack.pop()
            removable.add(key)
            parent = sources[key]["parent"]
            left_children[parent] -= 1
            if parent in sources and not left_children[parent]:
                stack.append(parent)
        return removable

    def _get_action_id(self, action: dict) -> tuple:
        """Returns what identifies a recorded action: its method and its input names"""
        return action["webHttpMethod"], tuple(action["inputs"])

    def _get_action_template(self, source_template: str, action: dict) -> tuple:
        """Returns what the actions of the same kind share: the template of their webSource, their method and their input names"""
        return (source_template, *self._get_action_id(action))

    def _load(self) -> dict:
        """Returns the content of websources.json, or an empty dictionary if it does not exist yet"""
        try:
            with open(self.file_path) as file:
                return json.load(file)
        except FileNotFoundError:
            return {}

    def _save(self, websources: dict) -> None:
        """Writes websources.json through a temporary file, so it is never left half written"""
        temp_path = self.file_path + ".tmp"
        with open(temp_path, "w") as file:
            json.dump(websources, file, indent=4)
        os.replace(temp_path, self.file_path)
