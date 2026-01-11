#!/usr/bin/env python3
"""
ACADOS code generation script for differential drive MPC
State: [x, y, theta, vr, vl] (5 states)
Control: [ar, al] (2 controls - accelerations of right and left wheels)
"""

from acados_template import AcadosOcp, AcadosOcpSolver, AcadosModel
import numpy as np
from casadi import SX, vertcat, sin, cos, sqrt, fmax, fmin, if_else, vertcat, dot


def export_robot_model():
    model_name = 'jackal_diff_drive'
    
    # Constants
    L = 0.37558  # Distance between wheels [m]
    
    # State variables: [x, y, theta, vr, vl]
    x = SX.sym('x')
    y = SX.sym('y')
    theta = SX.sym('theta')
    vr = SX.sym('vr')  # right wheel velocity
    vl = SX.sym('vl')  # left wheel velocity
    
    state = vertcat(x, y, theta, vr, vl)
    
    # Control variables: [ar, al]
    ar = SX.sym('ar')  # right wheel acceleration
    al = SX.sym('al')  # left wheel acceleration
    
    control = vertcat(ar, al)
    
    # Differential drive dynamics
    v = (vr + vl) / 2  # linear velocity
    omega = (vr - vl) / L  # angular velocity
    
    # Explicit dynamics: x_dot = f(x, u)
    f_expl = vertcat(
        v * cos(theta),  # dx/dt
        v * sin(theta),  # dy/dt
        omega,           # dtheta/dt
        ar,              # dvr/dt
        al               # dvl/dt
    )
    
    # State derivative symbolic variable
    x_dot = SX.sym('x_dot', 5)
    
    # Implicit dynamics: f_impl = x_dot - f(x, u)
    f_impl = x_dot - f_expl
    
    # Obstacle avoidance parameters (max 10 obstacles)
    max_obs = 10
    obs_x = SX.sym('obs_x', max_obs)  # obstacle x positions
    obs_y = SX.sym('obs_y', max_obs)  # obstacle y positions
    obs_active = SX.sym('obs_active', max_obs)  # 1 if active, 0 if not
    
    # Obstacle cost function
    obs_cost = 0.0
    collision_radius = 0.37  # Robot collision radius
    obs_range = 1.0  # Detection range
    
    # obstacle avoidance cost calculation
    for i in range(max_obs):
        # Distance from robot to obstacle
        dx = x - obs_x[i]
        dy = y - obs_y[i]
        dist = sqrt(dx**2 + dy**2 + 1e-6)  # Add small value for numerical stability
        
        # Tiered penalty based on distance
        # dist < 0.05m: collision detected, return large cost
        cost_collision = 1e6
        
        # 0.05m <= dist < 0.1m: +300
        cost_very_close = 300.0
        
        # 0.1m <= dist < 1m: obs_range - dist + 1/dist
        cost_close = obs_range - dist + 1.0/(dist + 1e-3)
        
        # dist >= 1m: 0
        cost_far = 0.0
        
        # Conditional cost assignment using CasADi if_else
        single_obs_cost = if_else(
            dist < 0.05,
            cost_collision,
            if_else(
                dist < 0.1,
                cost_very_close,
                if_else(
                    dist < obs_range,
                    cost_close,
                    cost_far
                )
            )
        )
        
        # Only add cost if obstacle is active
        obs_cost += obs_active[i] * single_obs_cost
    
    # Combine all parameters
    p = vertcat(obs_x, obs_y, obs_active)
    
    # Create ACADOS model
    model = AcadosModel()
    model.name = model_name
    model.x = state
    model.xdot = x_dot
    model.u = control
    model.f_impl_expr = f_impl
    model.f_expl_expr = f_expl
    model.p = p  # Parameters for obstacle positions
    
    return model, L, obs_cost


def setup_acados_ocp():
    # Create OCP
    ocp = AcadosOcp()
    
    # Export model
    model, L, obs_cost_expr = export_robot_model()
    ocp.model = model
    
    # Dimensions
    nx = 5  # state dimension
    nu = 2  # control dimension
    N = 25  # prediction horizon (increased for better planning)
    
    # Time horizon (2.5s with N=25 gives dt=0.1s per step)
    Tf = 2.5  # [s]
    ocp.solver_options.tf = Tf
    
    # Cost matrices
    # Stage cost: weighted tracking error + control effort
    Q = np.diag([5.0, 5.0, 1.0, 0.1, 0.1])  # state weights [x, y, theta, vr, vl]
    R = np.diag([1.0, 1.0])  # control weights [ar, al]
    
    # Terminal cost
    Q_e = np.diag([5.0, 5.0, 1.0, 0.0, 0.0])
    
    # Set cost - use EXTERNAL to combine tracking and obstacle costs
    ocp.cost.cost_type = 'EXTERNAL'
    ocp.cost.cost_type_e = 'EXTERNAL'
    
    x = model.x
    u = model.u
    p = model.p
    
    # Tracking cost (quadratic)
    # Reference will be passed as part of parameters
    x_ref = SX.sym('x_ref', nx)
    u_ref = SX.sym('u_ref', nu)
    
    tracking_cost = 0.5 * dot(x - x_ref, Q @ (x - x_ref)) + 0.5 * dot(u - u_ref, R @ (u - u_ref))
    
    # Total stage cost = tracking + obstacles
    total_cost = tracking_cost + obs_cost_expr
    
    # Update parameter vector to include references
    ocp.model.p = vertcat(p, x_ref, u_ref)
    
    ocp.model.cost_expr_ext_cost = total_cost
    
    # Terminal cost (tracking only, no obstacle cost at terminal)
    terminal_tracking_cost = 0.5 * dot(x - x_ref, Q_e @ (x - x_ref))
    ocp.model.cost_expr_ext_cost_e = terminal_tracking_cost
    
    # Set parameter dimensions
    max_obs = 10
    n_params = max_obs * 3 + nx + nu  # obs_x, obs_y, obs_active, x_ref, u_ref
    ocp.parameter_values = np.zeros(n_params)
    
    # Constraints
    # State constraints (only for vr and vl)
    ocp.constraints.idxbx = np.array([3, 4])  # constrain vr, vl
    ocp.constraints.lbx = np.array([-1.0, -1.0])  # bounds only for indices in idxbx
    ocp.constraints.ubx = np.array([1.0, 1.0])    # bounds only for indices in idxbx
    
    # Control constraints
    ocp.constraints.lbu = np.array([-1.0, -1.0])  # min accelerations
    ocp.constraints.ubu = np.array([1.0, 1.0])    # max accelerations
    ocp.constraints.idxbu = np.array([0, 1])
    
    # Nonlinear constraints for total velocity and angular velocity
    # v_total = vr + vl should be in [-2*v_max, 2*v_max]
    # omega = (vr - vl) / L should be in [w_min, w_max]
    v_max_total = 0.8
    w_max = 0.8

    x = model.x
    h_expr = vertcat(
        x[3] + x[4],  # vr + vl
        (x[3] - x[4]) / L  # omega
    )
    ocp.model.con_h_expr = h_expr
    ocp.constraints.lh = np.array([-2*v_max_total, -w_max])
    ocp.constraints.uh = np.array([2*v_max_total, w_max])
    
    # Initial state constraint (will be set online)
    ocp.constraints.x0 = np.zeros(nx)
    
    # Set dimensions
    ocp.solver_options.N_horizon = N  # Use N_horizon instead of deprecated dims.N
    
    # Solver options
    ocp.solver_options.qp_solver = 'PARTIAL_CONDENSING_HPIPM'
    ocp.solver_options.hessian_approx = 'GAUSS_NEWTON'
    ocp.solver_options.integrator_type = 'ERK'  # Explicit Runge-Kutta
    ocp.solver_options.nlp_solver_type = 'SQP_RTI'  # Real-time iteration (best for i3 CPU)
    ocp.solver_options.nlp_solver_max_iter = 1  # RTI uses 1 iteration per call
    ocp.solver_options.qp_solver_iter_max = 20  # Reduced for i3 CPU
    ocp.solver_options.tol = 1e-3  # Slightly relaxed tolerance for speed
    
    # Code generation options
    ocp.code_export_directory = 'c_generated_code'
    
    # Note: Parameter vector layout (total: 30 + 5 + 2 = 37 values)
    # [0:10]   - obs_x (10 obstacles)
    # [10:20]  - obs_y (10 obstacles)
    # [20:30]  - obs_active (10 obstacles)
    # [30:35]  - x_ref (5 state references)
    # [35:37]  - u_ref (2 control references)
    
    return ocp


def generate_solver():
    """Generate the ACADOS solver C code"""
    ocp = setup_acados_ocp()
    
    # Create solver
    acados_ocp_solver = AcadosOcpSolver(ocp, json_file='acados_ocp.json')
    
    print("ACADOS solver code generated successfully!")
    print("Generated files in: c_generated_code/")
    print("\nTo compile in your ROS package:")
    print("1. Copy c_generated_code/ to your package")
    print("2. Add ACADOS includes and libs to CMakeLists.txt")
    print("3. Link against acados library")
    
    return acados_ocp_solver


if __name__ == '__main__':
    generate_solver()
