// tt_um_lucas_rigsby_t6_skeleton.v: T6 schedule-gate skeleton (docs/spec.md T6, docs/microarch.md
// R-2 and R-8). It instantiates all 10 SRAM macros of the real design and keeps
// every one of them alive and observable. It is NOT the engine core.
//
//   IMEM: 4 banks x 2 x RM_IHPSG13_1P_64x16_c2 (lo = bits 15:0, hi = bits 31:16)
//   DMEM: 2 x RM_IHPSG13_1P_512x32_c2_bm_bist
//
// Targets: 0-3 = IMEM bank 0-3 (64 words), 4-5 = DMEM 0-1 (512 words).
//
// Host port (all uio pins are inputs; uio_in[3:0] pass through a 2-FF
// synchronizer, so the host may be slow and asynchronous to clk):
//   uio_in[0]   STB   the command runs on the rising edge of STB. Set CMD and
//                     ui_in first and hold them until STB falls again.
//   uio_in[2:1] CMD   0 LOAD : shift ui_in into the 56-bit command register
//                     1 EXEC : run the command in the command register
//                     2 BSEL : ui_in[1:0] selects the read-data byte on uo_out
//                     3 BIST : start the built-in march test (clears its flags)
//   uio_in[3]   VIEW  0: uo_out = read-data byte BSEL, 1: uo_out = status
//
// Command register (load 7 bytes, most significant first):
//   [55] write, [50:48] target, [40:32] address, [31:0] write data
// A read puts the word in the read-data register two cycles after EXEC.
//
// Status byte: {bist_done, bist_fail, bist_busy, 2'b0, first failing target}
//
// The BIST writes an address-unique pattern to every word of every macro, reads
// it all back with one read per clock, then repeats with the complement, so it
// exercises the SRAM clock-to-data-out path at full speed.
`default_nettype none

module tt_um_lucas_rigsby_t6_skeleton (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire [7:0] uio_in,
    output wire [7:0] uio_out,
    output wire [7:0] uio_oe,
    input  wire       ena,
    input  wire       clk,
    input  wire       rst_n
);
    localparam [1:0] C_LOAD = 2'd0, C_EXEC = 2'd1, C_BSEL = 2'd2, C_BIST = 2'd3;

    // ---- reset and host synchronizers ---------------------------------------
    wire rstn;
    rst_sync u_rst (.clk(clk), .rst_n(rst_n), .rst_core_n(rstn));

    wire [3:0] hs;   // {view, cmd[1:0], stb}
    sync_2ff #(.WIDTH(4)) u_hsync (.clk(clk), .rst_n(rstn), .d(uio_in[3:0]), .q(hs));

    reg  stb_q;
    wire stb_rise = hs[0] & ~stb_q;
    wire [1:0] cmd = hs[2:1];
    wire view = hs[3];

    // ---- registered SRAM request (stage A) -----------------------------------
    reg [5:0]  m_ren, m_wen;   // one-hot per target
    reg [8:0]  m_addr;
    reg [31:0] m_din;
    // read tag: valid, host (1) or BIST (0), target, expected data
    reg        a_v, a_host;
    reg [2:0]  a_t;
    reg [31:0] a_exp;
    // stage B: the SRAMs sampled the request at the edge that loaded this
    reg        b_v, b_host;
    reg [2:0]  b_t;
    reg [31:0] b_exp;

    // ---- the 10 macros -------------------------------------------------------
    wire [5:0]  m_men = m_ren | m_wen;
    wire [31:0] dout0, dout1, dout2, dout3, dout4, dout5;

    RM_IHPSG13_1P_64x16_c2 imem0_lo (.A_CLK(clk), .A_MEN(m_men[0]), .A_WEN(m_wen[0]), .A_REN(m_ren[0]),
        .A_ADDR(m_addr[5:0]), .A_DIN(m_din[15:0]), .A_DLY(1'b1), .A_DOUT(dout0[15:0]));
    RM_IHPSG13_1P_64x16_c2 imem0_hi (.A_CLK(clk), .A_MEN(m_men[0]), .A_WEN(m_wen[0]), .A_REN(m_ren[0]),
        .A_ADDR(m_addr[5:0]), .A_DIN(m_din[31:16]), .A_DLY(1'b1), .A_DOUT(dout0[31:16]));
    RM_IHPSG13_1P_64x16_c2 imem1_lo (.A_CLK(clk), .A_MEN(m_men[1]), .A_WEN(m_wen[1]), .A_REN(m_ren[1]),
        .A_ADDR(m_addr[5:0]), .A_DIN(m_din[15:0]), .A_DLY(1'b1), .A_DOUT(dout1[15:0]));
    RM_IHPSG13_1P_64x16_c2 imem1_hi (.A_CLK(clk), .A_MEN(m_men[1]), .A_WEN(m_wen[1]), .A_REN(m_ren[1]),
        .A_ADDR(m_addr[5:0]), .A_DIN(m_din[31:16]), .A_DLY(1'b1), .A_DOUT(dout1[31:16]));
    RM_IHPSG13_1P_64x16_c2 imem2_lo (.A_CLK(clk), .A_MEN(m_men[2]), .A_WEN(m_wen[2]), .A_REN(m_ren[2]),
        .A_ADDR(m_addr[5:0]), .A_DIN(m_din[15:0]), .A_DLY(1'b1), .A_DOUT(dout2[15:0]));
    RM_IHPSG13_1P_64x16_c2 imem2_hi (.A_CLK(clk), .A_MEN(m_men[2]), .A_WEN(m_wen[2]), .A_REN(m_ren[2]),
        .A_ADDR(m_addr[5:0]), .A_DIN(m_din[31:16]), .A_DLY(1'b1), .A_DOUT(dout2[31:16]));
    RM_IHPSG13_1P_64x16_c2 imem3_lo (.A_CLK(clk), .A_MEN(m_men[3]), .A_WEN(m_wen[3]), .A_REN(m_ren[3]),
        .A_ADDR(m_addr[5:0]), .A_DIN(m_din[15:0]), .A_DLY(1'b1), .A_DOUT(dout3[15:0]));
    RM_IHPSG13_1P_64x16_c2 imem3_hi (.A_CLK(clk), .A_MEN(m_men[3]), .A_WEN(m_wen[3]), .A_REN(m_ren[3]),
        .A_ADDR(m_addr[5:0]), .A_DIN(m_din[31:16]), .A_DLY(1'b1), .A_DOUT(dout3[31:16]));

    RM_IHPSG13_1P_512x32_c2_bm_bist dmem0 (.A_CLK(clk), .A_MEN(m_men[4]), .A_WEN(m_wen[4]), .A_REN(m_ren[4]),
        .A_ADDR(m_addr), .A_DIN(m_din), .A_DLY(1'b1), .A_DOUT(dout4), .A_BM({32{1'b1}}),
        .A_BIST_CLK(1'b0), .A_BIST_EN(1'b0), .A_BIST_MEN(1'b0), .A_BIST_WEN(1'b0), .A_BIST_REN(1'b0),
        .A_BIST_ADDR(9'd0), .A_BIST_DIN(32'd0), .A_BIST_BM(32'd0));
    RM_IHPSG13_1P_512x32_c2_bm_bist dmem1 (.A_CLK(clk), .A_MEN(m_men[5]), .A_WEN(m_wen[5]), .A_REN(m_ren[5]),
        .A_ADDR(m_addr), .A_DIN(m_din), .A_DLY(1'b1), .A_DOUT(dout5), .A_BM({32{1'b1}}),
        .A_BIST_CLK(1'b0), .A_BIST_EN(1'b0), .A_BIST_MEN(1'b0), .A_BIST_WEN(1'b0), .A_BIST_REN(1'b0),
        .A_BIST_ADDR(9'd0), .A_BIST_DIN(32'd0), .A_BIST_BM(32'd0));

    // read data of the target in stage B (valid at the edge that ends stage B)
    reg [31:0] dout_b;
    always @(*) begin
        case (b_t)
            3'd0:    dout_b = dout0;
            3'd1:    dout_b = dout1;
            3'd2:    dout_b = dout2;
            3'd3:    dout_b = dout3;
            3'd4:    dout_b = dout4;
            default: dout_b = dout5;
        endcase
    end

    // ---- BIST sequencer --------------------------------------------------------
    reg        bist_busy, bist_fail;
    reg [1:0]  bist_ph;      // 0 write P, 1 read P, 2 write ~P, 3 read ~P
    reg [2:0]  bist_t;
    reg [8:0]  bist_a;
    reg [1:0]  bist_drain;   // compares still in flight after the last read
    reg        bist_done;
    reg [2:0]  fail_t;

    wire [31:0] pat = {bist_t, bist_a, 4'hA, ~bist_t, ~bist_a, 4'h5} ^ {32{bist_ph[1]}};
    wire last_a = (bist_t[2] ? (bist_a == 9'd511) : (bist_a == 9'd63));
    wire last_t = (bist_t == 3'd5);

    // ---- host registers ----------------------------------------------------------
    reg [55:0] sh;
    reg [31:0] rdata;
    reg [1:0]  bsel;

    wire       h_wr = sh[55];
    wire [2:0] h_t  = sh[50:48];
    wire [5:0] h_oh = (h_t > 3'd5) ? 6'd0 : (6'd1 << h_t);

    always @(posedge clk) begin
        if (!rstn) begin
            stb_q <= 1'b0;
            m_ren <= 6'd0;  m_wen <= 6'd0;  m_addr <= 9'd0;  m_din <= 32'd0;
            a_v <= 1'b0;  a_host <= 1'b0;  a_t <= 3'd0;  a_exp <= 32'd0;
            b_v <= 1'b0;  b_host <= 1'b0;  b_t <= 3'd0;  b_exp <= 32'd0;
            bist_busy <= 1'b0;  bist_fail <= 1'b0;  bist_done <= 1'b0;  fail_t <= 3'd0;
            bist_ph <= 2'd0;  bist_t <= 3'd0;  bist_a <= 9'd0;  bist_drain <= 2'd0;
            sh <= 56'd0;  rdata <= 32'd0;  bsel <= 2'd0;
        end else begin
            stb_q <= hs[0];
            // requests are one-cycle pulses unless reissued below
            m_ren <= 6'd0;
            m_wen <= 6'd0;
            a_v   <= 1'b0;
            // stage A -> B
            b_v <= a_v;  b_host <= a_host;  b_t <= a_t;  b_exp <= a_exp;
            // stage B: the read data is on the macro outputs now
            if (b_v) begin
                if (b_host)
                    rdata <= dout_b;
                else if (dout_b != b_exp) begin
                    if (!bist_fail) fail_t <= b_t;
                    bist_fail <= 1'b1;
                end
            end

            if (bist_busy) begin
                m_addr <= bist_a;
                m_din  <= pat;
                if (bist_ph[0]) begin
                    m_ren <= 6'd1 << bist_t;
                    a_v <= 1'b1;  a_host <= 1'b0;  a_t <= bist_t;  a_exp <= pat;
                end else begin
                    m_wen <= 6'd1 << bist_t;
                end
                bist_a <= last_a ? 9'd0 : bist_a + 9'd1;
                if (last_a) begin
                    bist_t <= last_t ? 3'd0 : bist_t + 3'd1;
                    if (last_t) begin
                        bist_ph <= bist_ph + 2'd1;
                        if (bist_ph == 2'd3) begin
                            bist_busy  <= 1'b0;
                            bist_drain <= 2'd3;
                        end
                    end
                end
            end else if (bist_drain != 2'd0) begin
                bist_drain <= bist_drain - 2'd1;
                if (bist_drain == 2'd1) bist_done <= 1'b1;
            end else if (stb_rise) begin
                case (cmd)
                    C_LOAD: sh <= {sh[47:0], ui_in};
                    C_EXEC: begin
                        m_addr <= sh[40:32];
                        m_din  <= sh[31:0];
                        if (h_wr) m_wen <= h_oh;
                        else begin
                            m_ren <= h_oh;
                            a_v <= (h_oh != 6'd0);  a_host <= 1'b1;  a_t <= h_t;
                        end
                    end
                    C_BSEL: bsel <= ui_in[1:0];
                    C_BIST: begin
                        bist_busy <= 1'b1;  bist_fail <= 1'b0;  bist_done <= 1'b0;
                        fail_t <= 3'd0;  bist_ph <= 2'd0;  bist_t <= 3'd0;  bist_a <= 9'd0;
                    end
                endcase
            end
        end
    end

    reg [7:0] rbyte;
    always @(*) begin
        case (bsel)
            2'd0:    rbyte = rdata[7:0];
            2'd1:    rbyte = rdata[15:8];
            2'd2:    rbyte = rdata[23:16];
            default: rbyte = rdata[31:24];
        endcase
    end

    assign uo_out  = view ? {bist_done, bist_fail, bist_busy, 2'b00, fail_t} : rbyte;
    assign uio_out = 8'h00;
    assign uio_oe  = 8'h00;

    wire _unused = &{ena, uio_in[7:4], sh[54:51], sh[47:41], 1'b0};
endmodule
