from open_omada_device_agent import system_tools


def test_cpu_detail_has_one_whole_percent_per_core(monkeypatch):
    monkeypatch.setattr(
        system_tools.psutil, "cpu_percent", lambda interval=None, percpu=False: [2.4, 10.6, 0.0, 99.5]
    )

    assert system_tools.get_cpu_detail() == {"cpuNum": 4, "cpuUtiArray": [2, 11, 0, 100]}
