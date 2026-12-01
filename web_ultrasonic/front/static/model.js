// device 목록 조회
async function loadDevices() {
    try {
        const response = await fetch(
            "/api/db/devices?named=true&last_sensor=ULTRASONIC"
        );
        if (!response.ok) {
            throw new Error("HTTP 오류: " + response.status);
        }
        const devices = await response.json();

        const select = document.getElementById("sensor");
        select.innerHTML = '<option value="">센서를 선택하세요</option>';
        devices.forEach(device => {
            const option = document.createElement("option");

            option.value = device.mac;
            option.textContent = device.display_name || device.mac;

            select.appendChild(option);
        });

    } catch (error) {
        console.error("기기 목록 조회 실패:", error);
    }
}

// 날짜 설정
function formatDate(date) {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');

    return `${year}-${month}-${day}`;
}

function setDefaultDates() {
    const today = new Date();

    const weekAgo = new Date(today);
    weekAgo.setDate(today.getDate() - 7);

    $('startDate').value = formatDate(weekAgo) + 'T00:00';
    $('endDate').value = formatDate(today) + 'T23:59';
}



