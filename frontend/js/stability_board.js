import { bytesText, flagChip, kbText, msText } from "./format.js";

export const StabilityBoard = {
  props: {
    snapshot: { type: Object, default: null },
  },
  computed: {
    flags() {
      return (this.snapshot && this.snapshot.budget) || {};
    },
    firstPacket() {
      return (this.snapshot && this.snapshot.first_packet) || {};
    },
    pendingPartial() {
      return Number(this.firstPacket.pending_partial_drafts || 0);
    },
    firstPacketComplete() {
      return this.firstPacket.first_packet_complete === true;
    },
    greenLit() {
      // 乙路径：有半标签未齐草稿时齐套绿必灭
      return this.snapshot && this.snapshot.budget_green && this.pendingPartial === 0;
    },
  },
  methods: { bytesText, kbText, msText, flagChip },
  template: `
    <section class="desk-panel">
      <header class="panel-head">
        <h2>内存与稳定看板</h2>
        <p>解码堆、尖峰与首包延迟；齐套绿须与堆占用同屏核对。</p>
      </header>
      <div v-if="snapshot" class="perf-grid">
        <div class="perf-card">
          <h3>解码堆</h3>
          <p class="big num">{{ kbText(snapshot.decode_heap_kb) }}</p>
          <p>{{ flagChip(flags.heap_ok, '在阈内', '越阈') }}</p>
        </div>
        <div class="perf-card">
          <h3>尖峰堆</h3>
          <p class="big num">{{ kbText(snapshot.peak_heap_kb) }}</p>
          <p>{{ flagChip(flags.peak_ok, '在阈内', '越阈') }}</p>
        </div>
        <div class="perf-card">
          <h3>首包</h3>
          <p class="big num">{{ msText(snapshot.ttfb_ms) }}</p>
          <p>{{ flagChip(flags.ttfb_ok, '达标', '偏慢') }}</p>
        </div>
        <div class="perf-card">
          <h3>首包完成面</h3>
          <p class="big">{{ firstPacketComplete ? '已达成' : '未达成' }}</p>
          <p>
            <span :class="firstPacketComplete ? 'chip-ok' : 'chip-warn'">
              半标签草稿 {{ pendingPartial }} 路
            </span>
          </p>
        </div>
        <div class="perf-card">
          <h3>齐套绿</h3>
          <p class="big">{{ greenLit ? '已亮' : '未亮' }}</p>
          <p>稳定分 {{ snapshot.stability }}</p>
        </div>
        <p class="wide-note">已解码样本 {{ snapshot.samples_decoded }} · 拒收 {{ snapshot.rejects_count }} · 载荷 {{ bytesText(snapshot.payload_bytes) }}</p>
        <p class="wide-note muted" v-if="pendingPartial > 0">
          有 {{ pendingPartial }} 路半标签未齐，首包/齐套绿按乙路径强制不亮，防假绿。
        </p>
        <p class="wide-note muted" v-else>{{ snapshot.notes }}</p>
      </div>
      <p v-else class="muted">尚无快照</p>
    </section>
  `,
};