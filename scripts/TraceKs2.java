// Export selected ARM/Thumb functions and direct calls from the local K-S2 image.
//@category Pentax

import java.io.PrintWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.HashSet;
import java.util.Set;

import ghidra.app.cmd.disassemble.ArmDisassembleCommand;
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.Instruction;
import ghidra.program.model.listing.InstructionIterator;
import ghidra.program.model.symbol.Reference;

public class TraceKs2 extends GhidraScript {
    private record Seed(long pointer, int depth) {}

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length < 3) {
            throw new IllegalArgumentException("usage: output.txt follow-depth arm-or-thumb-pointer ...");
        }
        int depth = Integer.parseInt(args[1]);
        ArrayDeque<Seed> queue = new ArrayDeque<>();
        for (int i = 2; i < args.length; i++) {
            queue.add(new Seed(Long.decode(args[i]), depth));
        }
        Set<Long> visited = new HashSet<>();
        DecompInterface decompiler = new DecompInterface();
        if (!decompiler.openProgram(currentProgram)) {
            throw new IllegalStateException(decompiler.getLastMessage());
        }
        try (PrintWriter out = new PrintWriter(Files.newBufferedWriter(
                Path.of(args[0]), StandardCharsets.UTF_8))) {
            out.println(currentProgram.getLanguageID() + " mapped-from=" +
                currentProgram.getMemory().getMinAddress());
            while (!queue.isEmpty()) {
                monitor.checkCancelled();
                Seed seed = queue.remove();
                long pointer = seed.pointer();
                Address address = toAddr(pointer & ~1L);
                if (!currentProgram.getMemory().contains(address) || !visited.add(address.getOffset())) {
                    continue;
                }
                if (getInstructionAt(address) == null) {
                    new ArmDisassembleCommand(address, null, (pointer & 1) != 0)
                        .applyTo(currentProgram, monitor);
                }
                Function function = getFunctionAt(address);
                if (function == null && getInstructionAt(address) != null) {
                    function = createFunction(address, null);
                }
                out.println("\n===== " + address + " depth=" + seed.depth() + " =====");
                if (function == null) {
                    out.println("Function unavailable");
                    continue;
                }
                InstructionIterator lines = currentProgram.getListing().getInstructions(
                    function.getBody(), true);
                while (lines.hasNext()) {
                    Instruction line = lines.next();
                    out.print(line.getAddress() + " " + line);
                    for (Reference ref : line.getReferencesFrom()) {
                        out.print(" [" + ref.getReferenceType() + " " + ref.getToAddress() + "]");
                    }
                    if (seed.depth() > 0 && line.getFlowType().isCall()) {
                        for (Address target : line.getFlows()) {
                            long entry = target.getOffset();
                            var tMode = currentProgram.getProgramContext().getValue(
                                currentProgram.getRegister("TMode"), target, false);
                            queue.add(new Seed(entry | (tMode != null && tMode.signum() != 0 ? 1 : 0),
                                               seed.depth() - 1));
                        }
                    }
                    out.println();
                }
                DecompileResults result = decompiler.decompileFunction(function, 20, monitor);
                out.println(result.decompileCompleted() ? result.getDecompiledFunction().getC()
                    : result.getErrorMessage());
                out.flush();
            }
            if (out.checkError()) {
                throw new IllegalStateException("failed to write trace");
            }
        } finally {
            decompiler.dispose();
        }
    }
}
