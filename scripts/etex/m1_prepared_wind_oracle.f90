program m1_prepared_wind_oracle
  ! Observe the unchanged regional metre-coordinate transform and #186 controls.
  use par_mod, only: numpf
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, loutrestart, lcw
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, nxfield, ny, &
    nuvz, nwz, nz, nuvzmax, nwzmax, nzmax, ps, tt2, td2, qvh, tth, etauvheight, etawheight, &
    height, uu, vv, ww, dxconst, dyconst
  use verttransform_mod, only: verttransform_ecmwf, verttransform_ecmwf_heights, verttransform_ecmwf_windfields
  implicit none
  integer, parameter :: slot=1, nx_grid=65, ny_grid=41, levels=138
  character(len=10), parameter :: members(3)=['1994102321','1994102400','1994102403']
  integer, parameter :: xs(4)=[24,24,25,25], ys(4)=[20,21,20,21]
  character(len=1024) :: input_dir, output_dir
  integer :: member, stream, column, x, y, control
  real :: physical_dx, physical_dy
  real, allocatable :: u(:,:,:), v(:,:,:), w(:,:,:), pv(:,:,:), pressure(:,:,:), rho(:,:,:), derivative(:,:,:)
  real :: controls(levels,4,3)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, output_dir)
  if (len_trim(input_dir)==0 .or. len_trim(output_dir)==0 .or. numpf/=1) error stop 'invalid oracle arguments'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  ipin=0; loutrestart=-1; lcw=.false.
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(size(members)))
  do member=1,size(members)
    wfname(member)=members(member)//'/complete.grib'
  enddo
  call gridcheck_ecmwf
  if (nxfield/=nx_grid .or. ny/=ny_grid .or. nxmax/=nx_grid .or. nymax/=ny_grid .or. &
      nuvz/=levels .or. nwz/=levels .or. nz/=levels .or. lprecint) error stop 'unexpected ERA5 reader layout'
  allocate(u(0:nxmax-1,0:nymax-1,nuvzmax), v(0:nxmax-1,0:nymax-1,nuvzmax), &
    w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax), &
    pressure(0:nxmax-1,0:nymax-1,nuvzmax), rho(0:nxmax-1,0:nymax-1,nuvzmax), derivative(0:nxmax-1,0:nymax-1,nzmax))
  pv=0.
  physical_dx=dxconst
  physical_dy=dyconst

  do member=1,size(members)
    call readwind_ecmwf(member,slot,u,v,w)
    call verttransform_ecmwf(slot,u,v,w,pv)
    open(newunit=stream,file=trim(output_dir)//'/'//members(member)//'.original.f32', &
      status='new', access='stream',form='unformatted',action='write')
    write(stream) height(1:levels)
    do column=1,size(xs)
      x=xs(column); y=ys(column)
      write(stream) u(x,y,1:levels),v(x,y,1:levels),w(x,y,1:levels), &
        uu(x,y,1:levels,slot),vv(x,y,1:levels,slot),ww(x,y,1:levels,slot)
    enddo

    call verttransform_ecmwf_heights(nxmax-1,nymax-1,tt2(:,:,1,slot),td2(:,:,1,slot), &
      ps(:,:,1,slot),qvh(:,:,:,slot),tth(:,:,:,slot),pressure,rho,derivative, &
      etauvheight(:,:,:,slot),etawheight(:,:,:,slot))
    do control=1,3
      dxconst=0.; dyconst=0.
      if (control==2) dxconst=physical_dx
      if (control==3) dyconst=physical_dy
      call verttransform_ecmwf_windfields(slot,nxmax-1,nymax-1,u,v,w,pv,rho,pressure,derivative)
      do column=1,size(xs)
        controls(:,column,control)=ww(xs(column),ys(column),1:levels,slot)
      enddo
    enddo
    dxconst=physical_dx; dyconst=physical_dy
    do column=1,size(xs)
      x=xs(column); y=ys(column)
      write(stream) w(x,y,1:levels)*derivative(x,y,1:levels),controls(:,column,:)
    enddo
    close(stream)
  enddo
end program
