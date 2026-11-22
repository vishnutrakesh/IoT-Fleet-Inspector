import unittest
from dashboard.visuals import chart,metric
class Dashboard(unittest.TestCase):
    def test_chart_uses_values_and_preserves_network_gap(self):
        f=lambda t,v:{"t":t,"values":{"temperature_c":v}}
        fig=chart([("Atlas",[f(100,24),f(101,None),f(120,27)])],"temperature_c")
        self.assertEqual(list(fig.data[0].y),[24,None,None,27])
        self.assertFalse(fig.data[0].connectgaps)
        self.assertEqual(metric(None,"°C"),"—")
