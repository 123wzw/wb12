const API_BASE = "http://localhost:8000/api";
const WS_BASE = "ws://localhost:8000/ws/progress";

let selectedFile = null;
let tasks = [];
let ws = null;

const uploadArea = document.getElementById("uploadArea");
const fileInput = document.getElementById("fileInput");
const uploadBtn = document.getElementById("uploadBtn");
const codecSelect = document.getElementById("codecSelect");
const userIdInput = document.getElementById("userIdInput");
const uploadProgress = document.getElementById("uploadProgress");
const uploadProgressFill = document.getElementById("uploadProgressFill");
const uploadProgressText = document.getElementById("uploadProgressText");
const tasksList = document.getElementById("tasksList");
const refreshBtn = document.getElementById("refreshBtn");
const connectionStatus = document.getElementById("connectionStatus");
const connectionText = document.getElementById("connectionText");
const filterUserId = document.getElementById("filterUserId");
const filterStatus = document.getElementById("filterStatus");
const exportCsvBtn = document.getElementById("exportCsvBtn");

function formatFileSize(bytes) {
    if (!bytes) return "0 B";
    const k = 1024;
    const sizes = ["B", "KB", "MB", "GB"];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + " " + sizes[i];
}

function formatDuration(seconds) {
    if (!seconds) return "00:00";
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = Math.floor(seconds % 60);
    if (h > 0) {
        return `${h}:${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
    }
    return `${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
}

function formatDate(dateStr) {
    const date = new Date(dateStr);
    return date.toLocaleString("zh-CN");
}

function getStatusText(status) {
    const map = {
        pending: "等待中",
        queued: "队列中",
        processing: "处理中",
        uploading: "上传S3",
        paused: "已暂停",
        completed: "已完成",
        failed: "失败",
        cancelled: "已取消"
    };
    return map[status] || status;
}

function getResolutionText(resolution) {
    const map = {
        original: "原画质",
        "480p": "480p",
        "720p": "720p",
        "1080p": "1080p",
        "1440p": "1440p",
        "2160p": "2160p"
    };
    return map[resolution] || resolution;
}

function updateStats() {
    const counts = {
        queued: tasks.filter(t => t.status === "queued" || t.status === "pending").length,
        processing: tasks.filter(t => t.status === "processing" || t.status === "uploading").length,
        completed: tasks.filter(t => t.status === "completed").length,
        failed: tasks.filter(t => t.status === "failed").length
    };

    document.getElementById("queuedCount").textContent = counts.queued;
    document.getElementById("processingCount").textContent = counts.processing;
    document.getElementById("completedCount").textContent = counts.completed;
    document.getElementById("failedCount").textContent = counts.failed;
}

function buildProgressText(task) {
    const parts = [];
    parts.push(`${task.progress.toFixed(2)}%`);

    if (task.current_frame && task.total_frames) {
        parts.push(`帧 ${task.current_frame}/${task.total_frames}`);
    } else if (task.current_frame) {
        parts.push(`帧 ${task.current_frame}`);
    }

    if (task.fps) {
        parts.push(`${task.fps.toFixed(1)} fps`);
    }

    return parts.join(" · ");
}

function renderTasks() {
    if (tasks.length === 0) {
        tasksList.innerHTML = `
            <div class="empty-state">
                <p>暂无任务，上传一个视频开始吧！</p>
            </div>
        `;
        updateStats();
        return;
    }

    tasksList.innerHTML = tasks.map(task => `
        <div class="task-card" data-task-id="${task.task_id}">
            <div class="task-header">
                <div class="task-info">
                    <h3>${task.filename} <span class="task-resolution">${getResolutionText(task.resolution)}</span></h3>
                    <div class="task-meta">
                        <span>🎯 ${task.codec.toUpperCase()}</span>
                        <span>📦 ${formatFileSize(task.file_size)}</span>
                        ${task.duration ? `<span>⏱ ${formatDuration(task.duration)}</span>` : ""}
                        ${task.worker_id ? `<span>👷 ${task.worker_id}</span>` : ""}
                        ${task.user_id ? `<span>👤 ${task.user_id}</span>` : ""}
                        ${task.retry_count > 0 ? `<span style="color:#e53e3e;">🔄 重试 ${task.retry_count}</span>` : ""}
                        <span>📅 ${formatDate(task.created_at)}</span>
                    </div>
                </div>
                <span class="status-badge status-${task.status}">${getStatusText(task.status)}</span>
            </div>

            ${task.status !== "completed" && task.status !== "failed" && task.status !== "cancelled" ? `
                <div class="task-progress">
                    <div class="progress-bar">
                        <div class="progress-fill" style="width: ${task.progress.toFixed(2)}%"></div>
                    </div>
                    <div class="task-progress-text">
                        <span class="frame-info">${buildProgressText(task)}</span>
                    </div>
                </div>
            ` : task.status === "completed" ? `
                <div class="task-progress">
                    <div class="progress-bar">
                        <div class="progress-fill" style="width: 100%"></div>
                    </div>
                    <div class="task-progress-text">
                        100% · 输出大小: ${formatFileSize(task.output_size)}
                        ${task.file_size ? `· 压缩率: ${(100 - (task.output_size / task.file_size * 100)).toFixed(1)}%` : ""}
                        ${task.s3_url ? `· <a href="${task.s3_url}" target="_blank" class="s3-link">☁️ S3链接</a>` : ""}
                    </div>
                </div>
            ` : ""}

            ${task.error_message ? `<div class="task-error">${task.error_message}</div>` : ""}

            <div class="task-actions">
                ${task.status === "processing" ? `<button class="btn-pause" onclick="controlTask('${task.task_id}', 'pause')">⏸ 暂停</button>` : ""}
                ${task.status === "paused" ? `<button class="btn-resume" onclick="controlTask('${task.task_id}', 'resume')">▶ 继续</button>` : ""}
                ${task.status === "processing" || task.status === "paused" || task.status === "queued" ? `<button class="btn-cancel" onclick="controlTask('${task.task_id}', 'cancel')">✕ 取消</button>` : ""}
                <button class="btn-delete" onclick="deleteTask('${task.task_id}')">🗑 删除</button>
            </div>
        </div>
    `).join("");

    updateStats();
}

async function loadTasks() {
    try {
        const params = new URLSearchParams();
        const uid = filterUserId.value.trim();
        const status = filterStatus.value;
        if (uid) params.set("user_id", uid);
        if (status) params.set("status", status);

        const response = await fetch(`${API_BASE}/tasks?${params.toString()}`);
        tasks = await response.json();
        renderTasks();
    } catch (error) {
        console.error("Failed to load tasks:", error);
    }
}

async function uploadVideo() {
    if (!selectedFile) return;

    const checkedRes = Array.from(document.querySelectorAll(".res-checkbox:checked")).map(cb => cb.value);
    if (checkedRes.length === 0) {
        alert("请至少选择一个转码档位");
        return;
    }

    const formData = new FormData();
    formData.append("file", selectedFile);
    formData.append("codec", codecSelect.value);
    formData.append("resolutions", checkedRes.join(","));
    const uid = userIdInput.value.trim();
    if (uid) formData.append("user_id", uid);

    uploadProgress.style.display = "block";
    uploadBtn.disabled = true;

    try {
        const xhr = new XMLHttpRequest();

        xhr.upload.addEventListener("progress", (e) => {
            if (e.lengthComputable) {
                const percent = (e.loaded / e.total) * 100;
                uploadProgressFill.style.width = percent + "%";
                uploadProgressText.textContent = `上传中... ${percent.toFixed(1)}%`;
            }
        });

        xhr.addEventListener("load", () => {
            if (xhr.status >= 200 && xhr.status < 300) {
                const result = JSON.parse(xhr.responseText);
                uploadProgressText.textContent = `上传完成，已创建 ${result.length} 个转码任务`;
                selectedFile = null;
                uploadBtn.disabled = true;
                fileInput.value = "";
                setTimeout(() => {
                    uploadProgress.style.display = "none";
                    uploadProgressFill.style.width = "0%";
                }, 3000);
                loadTasks();
            } else {
                uploadProgressText.textContent = "上传失败: " + xhr.statusText;
                uploadBtn.disabled = false;
            }
        });

        xhr.addEventListener("error", () => {
            uploadProgressText.textContent = "上传失败";
            uploadBtn.disabled = false;
        });

        xhr.open("POST", `${API_BASE}/upload`);
        xhr.send(formData);
    } catch (error) {
        console.error("Upload failed:", error);
        uploadProgressText.textContent = "上传失败: " + error.message;
        uploadBtn.disabled = false;
    }
}

async function controlTask(taskId, action) {
    try {
        const response = await fetch(`${API_BASE}/tasks/${taskId}/control`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action })
        });
        if (response.ok) {
            loadTasks();
        } else {
            const data = await response.json();
            alert(data.detail || "操作失败");
        }
    } catch (error) {
        console.error("Control task failed:", error);
        alert("操作失败");
    }
}

async function deleteTask(taskId) {
    if (!confirm("确定要删除这个任务吗？相关文件也会被删除。")) return;

    try {
        const response = await fetch(`${API_BASE}/tasks/${taskId}`, {
            method: "DELETE"
        });
        if (response.ok) {
            tasks = tasks.filter(t => t.task_id !== taskId);
            renderTasks();
        }
    } catch (error) {
        console.error("Delete task failed:", error);
        alert("删除失败");
    }
}

function exportCsv() {
    const uid = filterUserId.value.trim();
    const status = filterStatus.value;
    const params = new URLSearchParams();
    if (uid) params.set("user_id", uid);
    if (status) params.set("status", status);

    window.open(`${API_BASE}/tasks/export/csv?${params.toString()}`, "_blank");
}

function connectWebSocket() {
    try {
        ws = new WebSocket(WS_BASE);

        ws.onopen = () => {
            connectionStatus.className = "connection-status connected";
            connectionText.textContent = "已连接";
        };

        ws.onmessage = (event) => {
            try {
                const data = JSON.parse(event.data);
                const taskIndex = tasks.findIndex(t => t.task_id === data.task_id);
                if (taskIndex !== -1) {
                    tasks[taskIndex].progress = data.progress;
                    tasks[taskIndex].status = data.status;
                    if (data.current_frame !== undefined) tasks[taskIndex].current_frame = data.current_frame;
                    if (data.total_frames !== undefined) tasks[taskIndex].total_frames = data.total_frames;
                    if (data.fps !== undefined) tasks[taskIndex].fps = data.fps;
                    renderTasks();
                } else {
                    loadTasks();
                }
            } catch (e) {
                console.error("Parse message failed:", e);
            }
        };

        ws.onclose = () => {
            connectionStatus.className = "connection-status disconnected";
            connectionText.textContent = "连接断开，重连中...";
            setTimeout(connectWebSocket, 3000);
        };

        ws.onerror = (error) => {
            console.error("WebSocket error:", error);
        };
    } catch (error) {
        console.error("Connect WebSocket failed:", error);
        setTimeout(connectWebSocket, 3000);
    }
}

uploadArea.addEventListener("click", () => fileInput.click());

uploadArea.addEventListener("dragover", (e) => {
    e.preventDefault();
    uploadArea.classList.add("dragover");
});

uploadArea.addEventListener("dragleave", () => {
    uploadArea.classList.remove("dragover");
});

uploadArea.addEventListener("drop", (e) => {
    e.preventDefault();
    uploadArea.classList.remove("dragover");
    if (e.dataTransfer.files.length > 0) {
        selectedFile = e.dataTransfer.files[0];
        updateSelectedFile();
    }
});

fileInput.addEventListener("change", (e) => {
    if (e.target.files.length > 0) {
        selectedFile = e.target.files[0];
        updateSelectedFile();
    }
});

function updateSelectedFile() {
    if (selectedFile) {
        uploadArea.innerHTML = `
            <div class="upload-icon">🎥</div>
            <p><strong>${selectedFile.name}</strong></p>
            <p style="font-size: 0.9rem; margin-top: 8px;">${formatFileSize(selectedFile.size)}</p>
        `;
        uploadBtn.disabled = false;
    }
}

uploadBtn.addEventListener("click", uploadVideo);
refreshBtn.addEventListener("click", loadTasks);
exportCsvBtn.addEventListener("click", exportCsv);
filterUserId.addEventListener("change", loadTasks);
filterStatus.addEventListener("change", loadTasks);

window.controlTask = controlTask;
window.deleteTask = deleteTask;

loadTasks();
connectWebSocket();
