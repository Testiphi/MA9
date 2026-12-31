package com.ma9.host.runtime

/** Each overlay tap acts only on the phase the user actually saw. */
internal class RecordingSession(private val show: (String, () -> Unit) -> Unit) {
    enum class Phase { ARMED, RECORDING, CANCELLED, FINISHING, CLOSED }

    @Volatile var phase = Phase.ARMED
        private set
    private var count = -1

    fun arm() = show("● 待进局录制：请进局开跑（进局自动记录 / 点此取消）") {
        synchronized(this) {
            if (phase == Phase.ARMED) phase = Phase.CANCELLED
        }
    }

    @Synchronized fun sampled(steps: Int) {
        if (phase !in setOf(Phase.ARMED, Phase.RECORDING) || count == steps) return
        phase = Phase.RECORDING
        count = steps
        show("● 录制中（已记 $steps 步 · 点此完成保存）") {
            synchronized(this) {
                if (phase == Phase.RECORDING) phase = Phase.FINISHING
            }
        }
    }

    @Synchronized fun close() { phase = Phase.CLOSED }

    companion object {
        fun missing(capture: Boolean, accessibility: Boolean, shell: Boolean): String? = when {
            !capture -> "缺少截屏授权，请回 MA9 首页开启画面采集，选择「整个屏幕」"
            !accessibility -> "请在系统设置 → 无障碍 → 已安装的服务中开启 MA9，再点开启录制"
            !shell -> "请启动 Shizuku 并授权 MA9，在首页连接 Shizuku 后再录制"
            else -> null
        }
    }
}
