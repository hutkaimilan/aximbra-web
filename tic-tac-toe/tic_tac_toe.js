// Tic Tac Toe - canvas-ra rajzolva

const canvas = document.getElementById("canvas");
const ctx = canvas.getContext("2d");
const status_label = document.getElementById("status");

const WIDTH = 450;
const HEIGHT = 450;
const CELL_SIZE = WIDTH / 3;

// a 8 nyerő sor (indexek a board listában)
const WIN_LINES = [
    [0, 1, 2], [3, 4, 5], [6, 7, 8],   // sorok
    [0, 3, 6], [1, 4, 7], [2, 5, 8],   // oszlopok
    [0, 4, 8], [2, 4, 6],              // átlók
];

let board = [];
let current_player = "X";
let winner = null;      // "X", "O", "draw" vagy null (még megy a játék)
let win_line = null;


function reset_game() {
    // új játék: üres tábla, X kezd
    board = ["", "", "", "", "", "", "", "", ""];
    current_player = "X";
    winner = null;
    win_line = null;
    draw();
}

function check_winner(board) {
    // visszaadja: "X" / "O" / "draw" / null, és a nyerő sort
    for (const line of WIN_LINES) {
        const [a, b, c] = line;
        if (board[a] !== "" && board[a] === board[b] && board[a] === board[c]) {
            return { result: board[a], line: line };
        }
    }
    if (!board.includes("")) {
        return { result: "draw", line: null };
    }
    return { result: null, line: null };
}

function make_move(index) {
    // lépés a megadott mezőre, ha szabad és még nincs vége
    if (winner !== null || board[index] !== "") {
        return;     // érvénytelen lépés, nem csinálunk semmit
    }
    board[index] = current_player;

    const state = check_winner(board);
    winner = state.result;
    win_line = state.line;

    if (winner === null) {
        current_player = current_player === "X" ? "O" : "X";
    }
    draw();
}

function cell_center(index) {
    // a mező közepének koordinátái
    const col = index % 3;
    const row = Math.floor(index / 3);
    return [col * CELL_SIZE + CELL_SIZE / 2, row * CELL_SIZE + CELL_SIZE / 2];
}

function draw_x(x, y, color) {
    const size = CELL_SIZE * 0.3;
    ctx.strokeStyle = color;
    ctx.lineWidth = 10;
    ctx.beginPath();
    ctx.moveTo(x - size, y - size);
    ctx.lineTo(x + size, y + size);
    ctx.moveTo(x + size, y - size);
    ctx.lineTo(x - size, y + size);
    ctx.stroke();
}

function draw_o(x, y, color) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 10;
    ctx.beginPath();
    ctx.arc(x, y, CELL_SIZE * 0.3, 0, Math.PI * 2);
    ctx.stroke();
}

function draw() {
    ctx.clearRect(0, 0, WIDTH, HEIGHT);

    // rács
    ctx.strokeStyle = "white";
    ctx.lineWidth = 4;
    ctx.beginPath();
    for (let i = 1; i < 3; i++) {
        ctx.moveTo(i * CELL_SIZE, 0);
        ctx.lineTo(i * CELL_SIZE, HEIGHT);
        ctx.moveTo(0, i * CELL_SIZE);
        ctx.lineTo(WIDTH, i * CELL_SIZE);
    }
    ctx.stroke();

    // jelek
    for (let i = 0; i < 9; i++) {
        const [x, y] = cell_center(i);
        const highlighted = win_line !== null && win_line.includes(i);
        if (board[i] === "X") {
            draw_x(x, y, highlighted ? "yellow" : "orange");
        } else if (board[i] === "O") {
            draw_o(x, y, highlighted ? "yellow" : "lightblue");
        }
    }

    // állapot kiírása
    if (winner === "draw") {
        status_label.textContent = "Döntetlen!";
    } else if (winner !== null) {
        status_label.textContent = `${winner} nyert!`;
    } else {
        status_label.textContent = `${current_player} jön`;
    }
}

canvas.addEventListener("click", (event) => {
    // kattintás helye -> melyik mező
    const rect = canvas.getBoundingClientRect();
    const x = (event.clientX - rect.left) * (WIDTH / rect.width);
    const y = (event.clientY - rect.top) * (HEIGHT / rect.height);
    const col = Math.floor(x / CELL_SIZE);
    const row = Math.floor(y / CELL_SIZE);
    make_move(row * 3 + col);
});

document.addEventListener("keydown", (event) => {
    if (event.key === "r" || event.key === "R") {
        reset_game();
    }
});

reset_game();
