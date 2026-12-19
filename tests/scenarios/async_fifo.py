from waveview import Diagram

d = Diagram(
    title="异步 FIFO · 写指针同步与空标志释放", width=1000, end=65, theme="dark"
)
write = d.clock("wclk", freq="100MHz")
read = d.clock("rclk", freq="143MHz", phase="2ns")
with d.group("写域"):
    pointer = d.bus("wgray", width=3, fmt="bin", init=0)
with d.group("读域"):
    stage1 = d.bus("sync1", width=3, fmt="bin", init=0)
    stage2 = d.bus("sync2", width=3, fmt="bin", init=0)
    empty = d.wire("empty", init=1)
    d.wire("ren", init=0)
    d.bus("rgray", width=3, fmt="bin", init=0)

push = d.posedge(write, 2)(wgray=1)
capture = d.posedge(read)(sync1=1)
transfer = d.posedge(read)(sync2=1)
available = d.posedge(read)(empty=0, ren=1)
pop = d.posedge(read)(rgray=1, empty=1, ren=0)
d.arrow(push.wgray, capture.sync1, "跨域")
d.measure(push, available, "写入至可读")
d.marker(pop, "读出")
d.caption("单次写入，读域两级同步。空标志寄存输出，假设首级采样成功。")
samples = d.sample(read)
assert samples[2]["signals"]["wgray"]["sampled"] == "0b001"
assert samples[3]["signals"]["sync2"]["after"] == "0b001"
assert samples[5]["signals"]["empty"] == {"sampled": "0", "after": "1", "changed": True}
