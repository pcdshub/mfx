"""Tiny writer for AMI-II flowchart (.fc) JSON files.

Only the node classes the seeded_xas graphs use are described here.  The JSON layout follows
what the AMI-II flowchart GUI saves (ami/flowchart/Flowchart.py saveState, Node.saveState,
CtrlNode.saveState, SourceNode.saveState): {nodes, connects, viewbox, source_configuration,
library}.  Each node is {class, name, state{pos, enabled, viewed, latched, reset_on_run, label,
terminals?, ctrl?, widget?}}.
"""
import json

ANY = "typing.Any"
FLOAT = "float"
INT = "int"
A1 = "amitypes.array.Array1d"
A2 = "amitypes.array.Array2d"
A3 = "amitypes.array.Array3d"


def _term(io, ttype, removable=False, optional=False, group=None):
    return {"io": io, "removable": removable, "ttype": ttype, "optional": optional, "group": group}


class FC:
    def __init__(self, name):
        self.name = name
        self.nodes = []
        self.connects = []
        self._names = set()
        self._col = {}

    # -- placement: one column per "depth", nodes stacked downwards
    def _pos(self, col):
        n = self._col.get(col, 0)
        self._col[col] = n + 1
        return [100.0 + 260.0 * col, 80.0 + 110.0 * n]

    def _add(self, cls, name, col, state):
        assert name not in self._names, name
        self._names.add(name)
        st = {"pos": self._pos(col), "enabled": True, "viewed": state.pop("viewed", False),
              "latched": False, "reset_on_run": True, "label": state.pop("label", "")}
        st.update(state)
        self.nodes.append({"class": cls, "name": name, "state": st})
        return name

    def connect(self, n1, t1, n2, t2):
        self.connects.append([n1, t1, n2, t2])

    # -- node kinds -------------------------------------------------------
    def source(self, name, ttype, col=0):
        if name in self._names:
            return name
        return self._add("SourceNode", name, col, {"terminals": {"Out": _term("out", ttype)},
                                                    "source_kwargs": {}})

    def python(self, name, inputs, outputs, text, col=1, label=""):
        """inputs/outputs: list of (terminal_name, ttype, upstream (node, term) or None)."""
        terms = {}
        for tname, ttype, _ in inputs:
            terms[tname] = _term("in", ttype, removable=True)
        for tname, ttype in outputs:
            terms[tname] = _term("out", ttype, removable=True)
        self._add("PythonEditor", name, col, {"terminals": terms, "widget": {"text": text}, "label": label})
        for tname, _, up in inputs:
            if up is not None:
                self.connect(up[0], up[1], name, tname)
        return name

    def pick1(self, name, up, col=2):
        self._add("Pick1", name, col, {})
        self.connect(up[0], up[1], name, "In")
        return name

    def rolling(self, name, N, ups, col=2):
        terms = {}
        names = ["In"] + ["In.%d" % i for i in range(1, len(ups))]
        for i, t in enumerate(names):
            terms[t] = _term("in", ANY, removable=i > 0)
        terms["Count"] = _term("out", INT)
        terms["Out"] = _term("out", A1)
        self._add("RollingBuffer", name, col, {"terminals": terms, "ctrl": {"N": int(N)}})
        for t, up in zip(names, ups):
            self.connect(up[0], up[1], name, t)
        return name

    def mean_vs_scan(self, name, bin_up, value_ups, col=2):
        terms = {"Bin": _term("in", FLOAT), "Value": _term("in", FLOAT),
                 "Bins": _term("out", A1), "Counts": _term("out", A1)}
        vnames, cnames = ["Value"], ["Counts"]
        for i in range(1, len(value_ups)):
            g = "group.%d" % i
            terms["Value.%d" % i] = _term("in", FLOAT, removable=True, group=g)
            terms["Counts.%d" % i] = _term("out", A1, removable=True, group=g)
            vnames.append("Value.%d" % i)
            cnames.append("Counts.%d" % i)
        self._add("MeanVsScan", name, col, {"terminals": terms,
                                            "ctrl": {"binned": False, "bins": 10, "min": 0.0, "max": 10.0}})
        self.connect(bin_up[0], bin_up[1], name, "Bin")
        for t, up in zip(vnames, value_ups):
            self.connect(up[0], up[1], name, t)
        return name, cnames

    def average1d(self, name, up, N=120, col=2):
        self._add("Average1D", name, col, {"ctrl": {"N": int(N), "infinite": False}})
        self.connect(up[0], up[1], name, "In")
        return name

    def pvexport(self, name, alias, up, col=4, eventid="eventid"):
        """PvExport needs both inputs connected (an unconnected one aborts the whole apply)."""
        self.source(eventid, INT)
        self._add("PvExport", name, col, {"ctrl": {"alias": alias, "events": 2}})
        self.connect(up[0], up[1], name, "In")
        self.connect(eventid, "Out", name, "eventid")
        return name

    def scalar_plot(self, name, ups, npts=600, col=4, label=""):
        terms = {}
        names = ["Y"] + ["Y.%d" % i for i in range(1, len(ups))]
        for i, t in enumerate(names):
            terms[t] = _term("in", FLOAT, removable=i > 0)
        self._add("ScalarPlot", name, col, {"terminals": terms, "ctrl": {"Num Points": int(npts)},
                                            "viewed": True, "label": label})
        for t, up in zip(names, ups):
            self.connect(up[0], up[1], name, t)
        return name

    def line_plot(self, name, xy_ups, col=4, label=""):
        terms = {}
        for i, _ in enumerate(xy_ups):
            sx = "X" if i == 0 else "X.%d" % i
            sy = "Y" if i == 0 else "Y.%d" % i
            g = None if i == 0 else "group.%d" % i
            terms[sx] = _term("in", A1, removable=i > 0, group=g)
            terms[sy] = _term("in", A1, removable=i > 0, group=g)
        self._add("LinePlot", name, col, {"terminals": terms, "viewed": True, "label": label})
        for i, (xu, yu) in enumerate(xy_ups):
            sx = "X" if i == 0 else "X.%d" % i
            sy = "Y" if i == 0 else "Y.%d" % i
            self.connect(xu[0], xu[1], name, sx)
            self.connect(yu[0], yu[1], name, sy)
        return name

    def waveform(self, name, up, col=4, label=""):
        self._add("WaveformViewer", name, col, {"terminals": {"In": _term("in", A1)}, "viewed": True,
                                                "label": label})
        self.connect(up[0], up[1], name, "In")
        return name

    def image(self, name, up, col=4, label=""):
        self._add("ImageViewer", name, col, {"terminals": {"In": _term("in", A2)}, "viewed": True,
                                             "label": label})
        self.connect(up[0], up[1], name, "In")
        return name

    def objview(self, name, up, col=4, label=""):
        self._add("ObjectViewer", name, col, {"terminals": {"In": _term("in", ANY)}, "viewed": True,
                                              "label": label})
        self.connect(up[0], up[1], name, "In")
        return name

    # -- output -------------------------------------------------------------
    def to_dict(self):
        return {"nodes": self.nodes, "connects": self.connects,
                "viewbox": {"comments": []},
                "source_configuration": {"type": "hdf5", "interval": 0.01, "init_time": 0.5,
                                         "hb_period": 10, "files": [], "repeat": True},
                "library": {"paths": []}}

    def write(self, path):
        with open(path, "w") as f:
            json.dump(self.to_dict(), f, indent=1)
            f.write("\n")
