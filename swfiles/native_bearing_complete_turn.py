# SPDX-License-Identifier: LGPL-2.1-or-later
"""Close the proven trimmed steel bearing profile into a complete periodic Revolution."""
from math import hypot, radians

from .native_bearing_cap_attributes import _epoch, _owned, _role, _SECTIONS, _WALL_EPOCHS
from .native_bearing_full_rollback import _graph, _topology, _FULL_TOPOLOGY, _SECTOR_TOPOLOGY
from .native_bearing_sector_topology import _Sector
from .native_bearing_revolve_geometry import rewrite_partition
from .native_body_position import codecs, require
from .native_cylinder_2022_parasolid import split_partition
from .sw2fc import xt


def _tidy(graph, doomed):
    """Compact graph-local serialization handles, preserving all surviving semantic node IDs."""
    ref = type(graph.nodes[1].identity)
    nodes = {i:n for i,n in graph.nodes.items() if i not in doomed}
    indices = {i:n for n,i in enumerate(sorted(nodes),1)}
    def link(value):
        require(not value.target or value.target in indices,"Restoring the bearing would orphan a live link")
        return ref(indices.get(value.target,0))
    for idx,n in nodes.items():
        for at,(_,kind,count,transmitted) in enumerate(graph.schemas[n.kind].fields):
            if not transmitted or kind != "p":
                continue
            if count == 1:
                n.values[at] = link(n.values[at])
            else:
                n.values[at] = [link(x) for x in n.values[at]]
        n.identity = ref(indices[idx])
    graph.nodes = {indices[i]:n for i,n in nodes.items()}
    return indices


class _Complete(_Sector):
    def _prune(self, owner, head, previous, following, doomed):
        values = []
        current = self.target(owner,head)
        checked = set()
        prior = 0
        while current:
            require(current not in checked and self.target(current,previous)==prior,
                    "Broken native bearing object list")
            checked.add(current)
            if current not in doomed:
                values.append(current)
            prior, current = current,self.target(current,following)
        self.link(owner,head,values[0] if values else 0)
        for i,element in enumerate(values):
            self.link(element,previous,values[i-1] if i else 0)
            self.link(element,following,values[i+1] if i+1<len(values) else 0)

    def close(self, angle, mark):
        body, graph = self.body, self.graph
        face_roles = {_role(graph,graph.nodes[i],radians(angle)):i for i in self.ids(14)}
        require(set(face_roles)=={("side",i) for i in _WALL_EPOCHS}|{("cap",0),("cap",1)},
                "Expected two owned sector ends and twelve original bearing walls")
        caps = [face_roles["cap",end] for end in (0,1)]
        doomed = set(self.ids(18)+self.ids(29)+self.ids(30)+caps)
        doomed.update(self.target(face,"surface") for face in caps)
        doomed.update(self.target(face,"loop") for face in caps)
        doomed.update(edge for edge in self.ids(16) if self.target(edge,"curve") in doomed)
        doomed.update(fin for fin in self.ids(17) if self.target(fin,"edge") in doomed)
        for edge in self.ids(16):
            if edge in doomed:
                require(_owned(graph,graph.nodes[edge])=={"EDGE_AUTOMATION_2_2001":()},
                        "A meridian being retired carries unfamiliar native properties")
        def properties(owner):
            return {name:[graph.value(row,"values") for row in rows]
                    for name,rows in _owned(graph,graph.nodes[owner]).items()}
        ref=properties(face_roles["side",1])
        require(set(ref)=={"FACE_ID_2001","SWEntUnchanged","DOWNSTREAM_FACE_ID"},
                "Unqualified bearing provenance or per-face appearance")
        for (kind,role),face in face_roles.items():
            attrs=properties(face)
            expected=([74,75,1529948962,0,role] if kind=="side" else [40,75,1529948962,0,role,0])
            require(attrs.keys()==ref.keys() and attrs["DOWNSTREAM_FACE_ID"]==ref["DOWNSTREAM_FACE_ID"]
                    and len(attrs["FACE_ID_2001"])==2 and attrs["FACE_ID_2001"][0]==expected
                    and len(attrs["FACE_ID_2001"][1])==2 and attrs["FACE_ID_2001"][1][1]==0,
                    "A cap or wall no longer belongs to the original Revolution and sketch segment")
        for role in _WALL_EPOCHS:
            face = face_roles["side",role]
            loop = self.target(face,"loop")
            current = self.target(loop,"fin")
            circular = []
            for _ in range(4):
                if current not in doomed:
                    circular.append(current)
                current = self.target(current,"forward")
            require(len(circular)==2 and current==self.target(loop,"fin"),"Expected two independent native rims")
            # One closed circle bounds each axial end of this periodic wall.
            # A periodic edge has no vertex and its singleton fin loops back to itself.
            first, second = sorted(circular,key=lambda x:self.value(x,"sense")!="-")
            require(self.value(first,"sense")=="-" and self.value(second,"sense")=="+",
                    "Conflicting orientations of the restored wall rims")
            other = self.new(15,face=face)
            self.link(loop,"next",other)
            for boundary, fin in ((loop,first),(other,second)):
                self.loop(boundary,[fin])
                self.link(fin,"vertex",0)
                self.link(fin,"next_at_vx",0)
            surface = self.target(face,"surface")
            if graph.nodes[surface].kind==50:
                x,y,z = self.value(surface,"pvec")
                self.put(surface,"pvec",[x,0.,-hypot(y,z)])

        for owner, head, previous, following in (
            (body,"vertex","previous","next"), (body,"edge","previous","next"),
            (body,"boundary_curve","previous","next"), (body,"boundary_point","previous","next"),
            (body,"boundary_surface","previous","next"),
            (self.target(caps[0],"shell"),"face","previous","next"),
            (self.target(caps[0],"front_shell"),"front_face","previous_front","next_front"),
        ):
            self._prune(owner,head,previous,following,doomed)

        # Deleting the two caps and 24 meridians also removes their own native
        # face/edge attributes. Keep every independent wall and body property.
        for attr in self.ids(81):
            if self.target(attr,"owner") in doomed:
                doomed.add(attr)
                doomed.update(f.target for f in self.value(attr,"fields") if f.target)
        directory = self.target(body,"attribute_chains")
        block = self.target(directory,"list_block")
        entries = self.value(block,"entries")[:]
        for number,head in enumerate(entries[:self.value(block,"n_entries")]):
            chain = []
            cursor = head.target
            seen = set()
            while cursor:
                require(cursor not in seen,"Cyclic native attribute family")
                seen.add(cursor)
                if cursor not in doomed: chain.append(cursor)
                cursor = self.target(cursor,"next_of_type")
            require(chain,"The full bearing would lose an entire attribute family")
            entries[number] = self.codec["Reference"](chain[0])
            for j,attr in enumerate(chain):
                self.link(attr,"previous_of_type",chain[j-1] if j else 0)
                self.link(attr,"next_of_type",chain[j+1] if j+1<len(chain) else 0)
        self.put(block,"entries",entries)
        # With a closed ring the high word of each wall's native identity uses
        # the full-turn surface role. The low word is the original axis revision.
        def payload(owner,name):
            result, = _owned(graph,graph.nodes[owner])[name]
            return result
        match, = graph.value(payload(body,"BODY_MATCH"),"values")
        handles = {}
        for role,(full_offset,partial_offset) in _WALL_EPOCHS.items():
            row = payload(face_roles["side",role],"SWEntUnchanged")
            old, = graph.value(row,"values")
            axis = old & 0xffff
            require(old==_epoch(match,partial_offset,axis),"Sector wall changed its owner")
            graphic = _epoch(match,full_offset,axis)
            graph.set_value(row,"values",[graphic])
            handles[role] = ((graphic&0xffffffff)>>16,axis)
        self.put(body,"highest_node_id",self.local_id)
        self.put(1,"current_id",mark+3)
        self.put(1,"highest_id",mark+3)
        indices = _tidy(graph,doomed)
        require(_topology(graph)==_FULL_TOPOLOGY and len(graph.nodes)==250,
                "Incomplete collapse of the native bearing sector")
        return indices, handles


def complete_primary(partition, angle):
    # Validate every original line, circle, fin incidence, end and surface
    # against the angle before retiring either open end.
    rewrite_partition(partition,angle,angle)
    raw,_ = split_partition(partition)
    graph = _graph(raw)
    require(_topology(graph)==_SECTOR_TOPOLOGY,"Expected a native 608 bearing sector")
    mark=graph.value(graph.nodes[1],"current_id")
    require(11 <= mark < (1 << 31)-6 and (mark-11)%3==0
            and mark==graph.value(graph.nodes[1],"highest_id"),"Unqualified source material history")
    indices, handles = _Complete(graph,codecs()[1]).close(angle,mark)
    return graph.encode(xt),indices,handles,mark


def owned_full_selectors(partition):
    """Resolve both closed-wall chooser handles without a display-list cache."""
    raw,_=split_partition(partition)
    graph=_graph(raw)
    require(_topology(graph)==_FULL_TOPOLOGY and len(graph.nodes)==250,
            "Unrecognized complete native bearing geometry")
    value=graph.value
    def link(node,key,kind):
        found=graph.nodes.get(value(node,key).target)
        require(found is not None and found.kind==kind,"Unresolved periodic wall or circular trim")
        return found
    body,=(n for n in graph.nodes.values() if n.kind==12)
    fields=_owned(graph,body)
    require(value(fields["LAST_BODY_MODIFYING_FEATURE_ID"][0],"values")==[75],
            "The restored body belongs to a different feature")
    match,=value(fields["BODY_MATCH"][0],"values")
    result={}
    for face in (n for n in graph.nodes.values() if n.kind==14):
        attrs=_owned(graph,face)
        first,_=attrs["FACE_ID_2001"]
        feature=value(first,"values")
        role=feature[-1]
        require(role in _SECTIONS and role not in result and feature==[74,75,1529948962,0,role],
                "Unrecognized restored face producer")
        loop=link(face,"loop",15)
        supports=[]
        for end in range(2):
            require(link(loop,"face",14) is face,"Detached periodic trim")
            fin=link(loop,"fin",17)
            require(link(fin,"loop",15) is loop and link(fin,"forward",17) is fin and link(fin,"backward",17) is fin
                    and not value(fin,"vertex").target,"The face does not have two independent closed rings")
            edge=link(fin,"edge",16)
            circle=link(edge,"curve",31)
            require(link(circle,"owner",16) is edge,"Unbound circular support")
            x,y,z=value(circle,"centre")
            require(abs(y)+abs(z)<1e-12,"The restored ring left its sketch axis")
            supports.append((1000*x,1000*value(circle,"radius")))
            if end==0:
                loop=link(loop,"next",15)
            else:
                require(not value(loop,"next").target,"Unexpected additional closed contour")
        require(any(all(abs(x-y)<1e-8 for pair,wanted in zip(order,_SECTIONS[role],strict=True)
                        for x,y in zip(pair,wanted,strict=True)) for order in (supports,supports[::-1])),
                "A restored selector no longer selects its sketch wall")
        epoch,=attrs["SWEntUnchanged"]
        packed,=value(epoch,"values")
        require(packed==_epoch(match,_WALL_EPOCHS[role][0],packed&65535),
                "The periodic wall and body no longer share a native revision")
        result[role]=(packed&0xffffffff)>>16
    require(result.keys()==_SECTIONS.keys(),"A restored wall or physical selector is missing")
    return result[1],result[8]
