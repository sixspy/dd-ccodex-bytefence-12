import { bytesText, hexPreview, shortTime } from "./format.js";

const PHASE_LABEL = {
  "魔数未齐": "魔数未齐",
  "版本头未齐": "版本头未齐",
  "标签截断": "tag 半截",
  "长度域截断": "len 半截",
  "值域截断": "value 半截",
};

export const PartialDraftDesk = {
  props: {
    drafts: { type: Array, default: () => [] },
  },
  computed: {
    pendingDrafts() {
      return this.drafts.filter((d) => d.status === "pending");
    },
    completedDrafts() {
      return this.drafts.filter((d) => d.status !== "pending");
    },
  },
  methods: {
    bytesText,
    hexPreview,
    shortTime,
    phaseLabel(p) {
      return PHASE_LABEL[p] || p || "—";
    },
  },
  template: `
    <section class="desk-panel">
      <header class="panel-head">
        <h2>未齐草稿台（半标签面）</h2>
        <p>乙路径：断在 tag 边界的半包只留未齐草稿，正式册拼齐前零增，拼齐后一次成型。</p>
      </header>
      <div class="stats-row">
        <span>未齐 {{ pendingDrafts.length }} 路</span>
        <span>已拼齐 {{ completedDrafts.length }} 路</span>
      </div>
      <table class="registry-table">
        <thead><tr><th>状态</th><th>流</th><th>断点阶段</th><th>字节</th><th>预览</th><th>更新</th></tr></thead>
        <tbody>
          <tr v-for="d in drafts" :key="d.id" :class="{ 'row-pending': d.status === 'pending' }">
            <td>
              <span :class="d.status === 'pending' ? 'chip-warn' : 'chip-ok'">
                {{ d.status === "pending" ? "未齐·禁入册" : "已拼齐入册" }}
              </span>
            </td>
            <td class="num">{{ d.stream_id }}</td>
            <td>{{ phaseLabel(d.phase) }}</td>
            <td>{{ bytesText(d.byte_len) }}</td>
            <td class="num">{{ hexPreview(d.hex_preview, 40) }}</td>
            <td>{{ shortTime(d.updated_at) }}</td>
          </tr>
        </tbody>
      </table>
      <p v-if="!drafts.length" class="muted">暂无半标签草稿</p>
    </section>
  `,
};
